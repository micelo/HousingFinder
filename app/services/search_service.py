"""Search cycle orchestration.

One cycle: run providers concurrently (isolated + timed out), normalize,
enrich with distance, filter, deduplicate, persist, detect changes, notify.

Provider isolation is the central guarantee here: a provider that raises,
times out, or gets blocked is recorded as unhealthy and skipped, while
every other provider's results are still processed.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.config import AppConfig, Secrets
from app.database import session_scope
from app.http import BlockedRequestError, HttpFetcher
from app.logging import get_logger
from app.models.base import utcnow
from app.models.listing import Listing, ListingStatus
from app.models.notification import NotificationType
from app.models.provider import SearchCycle
from app.providers import build_provider
from app.providers.base import BaseProvider, RawListing
from app.repositories.geo_repository import GeoCacheRepository
from app.repositories.listing_repository import ListingRepository
from app.repositories.notification_repository import NotificationRepository
from app.repositories.provider_repository import CycleRepository, ProviderRepository
from app.services.deduplication_service import DeduplicationService
from app.services.distance_service import DistanceService
from app.services.matching_service import MatchingService, MatchResult
from app.services.notification_service import NotificationService
from app.telegram.client import TelegramClient

logger = get_logger(__name__)


@dataclass
class ProviderRun:
    """Outcome of one provider's search, successful or not."""

    provider: str
    listings: list[RawListing] = field(default_factory=list)
    error: str | None = None
    duration_ms: int = 0
    requests_made: int = 0
    cursor: int | None = None


@dataclass
class CycleStats:
    cycle_id: str
    listings_found: int = 0
    new_listings: int = 0
    updated_listings: int = 0
    matching_listings: int = 0
    notifications_sent: int = 0
    requests_made: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "cycle_id": self.cycle_id,
            "listings_found": self.listings_found,
            "new_listings": self.new_listings,
            "updated_listings": self.updated_listings,
            "matching_listings": self.matching_listings,
            "notifications_sent": self.notifications_sent,
            "requests_made": self.requests_made,
            "errors": self.errors,
        }


class SearchService:
    def __init__(self, config: AppConfig, secrets: Secrets, telegram: TelegramClient) -> None:
        self.config = config
        self.secrets = secrets
        self.telegram = telegram
        self.matcher = MatchingService(config.search)
        self.deduper = DeduplicationService()

    # ---- provider execution ------------------------------------------

    async def _run_provider(self, name: str, cursor: int) -> ProviderRun:
        """Run one provider under a timeout, converting failures into data."""
        started = time.monotonic()
        provider: BaseProvider | None = None
        try:
            provider_config = self.config.provider(name)
            kwargs: dict[str, Any] = {}
            if name == "flatfox":
                kwargs["high_water_mark"] = cursor
            provider = build_provider(name, self.config, provider_config)
            if kwargs:
                # Flatfox needs the incremental cursor injected post-construction.
                provider.high_water_mark = cursor
                provider.max_seen_pk = cursor

            listings = await asyncio.wait_for(
                provider.search(self.config.search),
                timeout=self.config.scheduler.provider_timeout_seconds,
            )
            duration_ms = int((time.monotonic() - started) * 1000)
            return ProviderRun(
                provider=name,
                listings=listings,
                duration_ms=duration_ms,
                requests_made=getattr(provider, "requests_made", 0),
                cursor=getattr(provider, "max_seen_pk", None),
            )
        except TimeoutError:
            return ProviderRun(
                provider=name,
                error=f"timed out after {self.config.scheduler.provider_timeout_seconds}s",
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        except BlockedRequestError as exc:
            return ProviderRun(provider=name, error=f"blocked: {exc}", duration_ms=int((time.monotonic() - started) * 1000))
        except Exception as exc:
            logger.exception("provider.failed", provider=name)
            return ProviderRun(
                provider=name,
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        finally:
            if provider is not None:
                try:
                    await provider.aclose()
                except Exception:
                    logger.warning("provider.close_failed", provider=name)

    async def _active_providers(self) -> list[str]:
        """Providers enabled in config AND not disabled at runtime."""
        configured = self.config.enabled_providers()
        async with session_scope() as session:
            repo = ProviderRepository(session)
            health = {h.provider: h for h in await repo.all()}
        return [name for name in configured if name not in health or health[name].enabled]

    # ---- main cycle ---------------------------------------------------

    async def run_cycle(self) -> dict[str, Any]:
        cycle_id = str(uuid.uuid4())
        started_at = utcnow()
        stats = CycleStats(cycle_id=cycle_id)
        log = logger.bind(cycle_id=cycle_id)

        providers = await self._active_providers()
        if not providers:
            log.warning("cycle.no_providers")
            return stats.as_dict()

        # Load each provider's incremental cursor.
        async with session_scope() as session:
            listing_repo = ListingRepository(session)
            cursors = {name: await listing_repo.max_provider_numeric_id(name) for name in providers}

        semaphore = asyncio.Semaphore(self.config.scheduler.max_concurrent_providers)

        async def guarded(name: str) -> ProviderRun:
            async with semaphore:
                return await self._run_provider(name, cursors.get(name, 0))

        runs = await asyncio.gather(*(guarded(name) for name in providers))

        # Record health and per-provider cycle rows.
        async with session_scope() as session:
            provider_repo = ProviderRepository(session)
            cycle_repo = CycleRepository(session)
            for run in runs:
                stats.requests_made += run.requests_made
                if run.error:
                    stats.errors.append(f"{run.provider}: {run.error}")
                    await provider_repo.record_failure(
                        run.provider,
                        run.error,
                        self.config.provider(run.provider).disable_after_consecutive_failures,
                    )
                else:
                    await provider_repo.record_success(run.provider, run.duration_ms)
                cycle_repo.add(
                    SearchCycle(
                        cycle_id=cycle_id,
                        provider=run.provider,
                        started_at=started_at,
                        finished_at=utcnow(),
                        duration_ms=run.duration_ms,
                        requests_made=run.requests_made,
                        listings_found=len(run.listings),
                        errors=run.error,
                    )
                )

        raw_listings = [item for run in runs for item in run.listings]
        stats.listings_found = len(raw_listings)
        log.info("cycle.fetched", providers=len(providers), listings=len(raw_listings))

        if raw_listings:
            await self._process_listings(raw_listings, stats, log)

        finished_at = utcnow()
        async with session_scope() as session:
            CycleRepository(session).add(
                SearchCycle(
                    cycle_id=cycle_id,
                    provider=None,
                    started_at=started_at,
                    finished_at=finished_at,
                    duration_ms=int((finished_at - started_at).total_seconds() * 1000),
                    requests_made=stats.requests_made,
                    listings_found=stats.listings_found,
                    new_listings=stats.new_listings,
                    updated_listings=stats.updated_listings,
                    matching_listings=stats.matching_listings,
                    notifications_sent=stats.notifications_sent,
                    errors="\n".join(stats.errors) or None,
                )
            )

        await self._alert_on_failures(runs)
        log.info("cycle.done", **{k: v for k, v in stats.as_dict().items() if k != "errors"})
        return stats.as_dict()

    async def _process_listings(self, raw_listings: list[RawListing], stats: CycleStats, log: Any) -> None:
        """Enrich, filter, persist and notify. One session for the whole batch."""
        geo_fetcher: HttpFetcher | None = None
        if self.config.geo.nominatim_enabled or self.config.geo.transport_api_enabled:
            hosts = set()
            if self.config.geo.nominatim_enabled:
                hosts.add("nominatim.openstreetmap.org")
            if self.config.geo.transport_api_enabled:
                hosts.add("transport.opendata.ch")
            geo_fetcher = HttpFetcher(
                user_agent=self.config.user_agent,
                allowed_hosts=hosts,
                requests_per_minute=min(
                    self.config.geo.nominatim_requests_per_minute,
                    self.config.geo.transport_requests_per_minute,
                ),
                timeout_seconds=self.config.http_timeout_seconds,
                max_response_bytes=self.config.max_response_bytes,
            )

        try:
            async with session_scope() as session:
                listing_repo = ListingRepository(session)
                notif_repo = NotificationRepository(session)
                distance = DistanceService(self.config, GeoCacheRepository(session), geo_fetcher)
                notifier = NotificationService(self.telegram, notif_repo, self.config, self.secrets)

                candidates = await listing_repo.recent_candidates()
                today = dt.date.today()

                for raw in raw_listings:
                    outcome = await self._process_one(
                        raw,
                        listing_repo=listing_repo,
                        distance=distance,
                        notifier=notifier,
                        candidates=candidates,
                        today=today,
                    )
                    if outcome is None:
                        continue
                    listing, is_new, changed, match, notified = outcome

                    if is_new:
                        stats.new_listings += 1
                        candidates.append(listing)
                    elif changed:
                        stats.updated_listings += 1
                    if match.matched:
                        stats.matching_listings += 1
                    if notified:
                        stats.notifications_sent += 1
        finally:
            if geo_fetcher is not None:
                await geo_fetcher.aclose()

    async def _process_one(
        self,
        raw: RawListing,
        *,
        listing_repo: ListingRepository,
        distance: DistanceService,
        notifier: NotificationService,
        candidates: list[Listing],
        today: dt.date,
    ) -> tuple[Listing, bool, bool, MatchResult, bool] | None:
        # --- enrich ---------------------------------------------------
        lat, lon = await distance.resolve_coordinates(
            latitude=raw.latitude,
            longitude=raw.longitude,
            address=raw.address,
            postal_code=raw.postal_code,
            city=raw.city,
        )
        distance_km = distance.distance_to_epfl_km(lat, lon, self.config.search)
        commute = await distance.public_transport_minutes(
            city=raw.city, postal_code=raw.postal_code, distance_km=distance_km
        )

        # --- match ----------------------------------------------------
        match = self.matcher.evaluate(raw, distance_km=distance_km, commute_minutes=commute, today=today)

        existing = await listing_repo.get_by_provider_id(raw.provider, raw.provider_listing_id)
        content_hash = raw.compute_content_hash()

        if existing is None:
            # --- cross-provider duplicate? ----------------------------
            duplicate = self.deduper.find_duplicate(raw, candidates)
            if duplicate is not None:
                duplicate.duplicate_urls = self.deduper.merge_urls(duplicate, raw.canonical_url)
                duplicate.last_seen_at = utcnow()
                duplicate.last_checked_at = utcnow()
                logger.info(
                    "listing.duplicate_merged",
                    provider=raw.provider,
                    into_listing_id=duplicate.id,
                    url=raw.canonical_url,
                )
                return None

            listing = self._to_model(raw, match, distance_km, commute, content_hash)
            listing_repo.add(listing)
            await listing_repo.flush()

            notified = False
            if match.matched and match.score >= self.config.search.min_match_score_to_notify:
                notified = await notifier.notify_listing(
                    listing, NotificationType.NEW_LISTING, match.unknown_fields
                )
            return listing, True, False, match, notified

        # --- existing listing: detect material change ------------------
        changed = existing.content_hash != content_hash
        notification_type = self._classify_change(existing, raw, match) if changed else None

        previous_score = existing.match_score or 0
        self._apply_update(existing, raw, match, distance_km, commute, content_hash, changed)

        notified = False
        if notification_type is not None and match.matched:
            if match.score >= self.config.search.min_match_score_to_notify:
                notified = await notifier.notify_listing(existing, notification_type, match.unknown_fields)
        elif (
            changed
            and match.matched
            and previous_score < self.config.search.min_match_score_to_notify
            and match.score >= self.config.search.min_match_score_to_notify
        ):
            # Partial match became a strong match.
            notified = await notifier.notify_listing(
                existing, NotificationType.SCORE_IMPROVED, match.unknown_fields
            )

        return existing, False, changed, match, notified

    def _classify_change(self, existing: Listing, raw: RawListing, match: MatchResult) -> str | None:
        """Map a content change onto a notification type, or None if not notable."""
        new_total = raw.effective_total_cost()
        old_total = existing.total_monthly_cost_chf

        if new_total is not None and old_total is not None and new_total < old_total - 0.01:
            return NotificationType.PRICE_DROP

        if existing.status != ListingStatus.ACTIVE:
            return NotificationType.BECAME_AVAILABLE

        if raw.available_from != existing.available_from or raw.available_until != existing.available_until:
            return NotificationType.AVAILABILITY_CHANGED

        # Title/description edits are not worth a notification.
        return None

    def _to_model(
        self,
        raw: RawListing,
        match: MatchResult,
        distance_km: float | None,
        commute: int | None,
        content_hash: str,
    ) -> Listing:
        now = utcnow()
        return Listing(
            provider=raw.provider,
            provider_listing_id=raw.provider_listing_id,
            canonical_url=raw.canonical_url,
            title=raw.title,
            description=raw.description,
            monthly_base_rent_chf=raw.monthly_base_rent_chf,
            monthly_additional_costs_chf=raw.monthly_additional_costs_chf,
            total_monthly_cost_chf=raw.effective_total_cost(),
            deposit_chf=raw.deposit_chf,
            property_type=str(raw.property_type) if raw.property_type else None,
            room_count=raw.room_count,
            shared_accommodation=raw.shared_accommodation,
            private_room=raw.private_room,
            furnished=raw.furnished,
            available_from=raw.available_from,
            available_until=raw.available_until,
            minimum_rental_months=raw.minimum_rental_months,
            maximum_rental_months=raw.maximum_rental_months,
            address=raw.address,
            postal_code=raw.postal_code,
            city=raw.city,
            latitude=raw.latitude,
            longitude=raw.longitude,
            distance_to_epfl_km=distance_km,
            estimated_public_transport_minutes=commute,
            utilities_included=raw.utilities_included,
            student_friendly=raw.student_friendly,
            guarantor_required=raw.guarantor_required,
            virtual_viewing=raw.virtual_viewing,
            registration_allowed=raw.registration_allowed,
            contact_name=raw.contact_name,
            contact_method=raw.contact_method,
            image_urls="\n".join(raw.image_urls) or None,
            match_score=match.score,
            matched=match.matched,
            rejection_reason=match.rejection_reason,
            dedup_group=raw.dedup_fingerprint(),
            content_hash=content_hash,
            status=ListingStatus.ACTIVE,
            first_seen_at=now,
            last_seen_at=now,
            last_checked_at=now,
        )

    @staticmethod
    def _apply_update(
        listing: Listing,
        raw: RawListing,
        match: MatchResult,
        distance_km: float | None,
        commute: int | None,
        content_hash: str,
        changed: bool,
    ) -> None:
        now = utcnow()
        listing.title = raw.title
        listing.description = raw.description
        listing.monthly_base_rent_chf = raw.monthly_base_rent_chf
        listing.monthly_additional_costs_chf = raw.monthly_additional_costs_chf
        listing.total_monthly_cost_chf = raw.effective_total_cost()
        listing.room_count = raw.room_count
        listing.furnished = raw.furnished
        listing.available_from = raw.available_from
        listing.available_until = raw.available_until
        listing.distance_to_epfl_km = distance_km
        listing.estimated_public_transport_minutes = commute
        listing.match_score = match.score
        listing.matched = match.matched
        listing.rejection_reason = match.rejection_reason
        listing.content_hash = content_hash
        listing.status = ListingStatus.ACTIVE
        listing.last_seen_at = now
        listing.last_checked_at = now
        if changed:
            listing.last_changed_at = now

    async def _alert_on_failures(self, runs: list[ProviderRun]) -> None:
        """Alert once per provider when it looks genuinely broken."""
        failed = [r for r in runs if r.error]
        if not failed:
            return

        async with session_scope() as session:
            notifier = NotificationService(
                self.telegram, NotificationRepository(session), self.config, self.secrets
            )
            health = {h.provider: h for h in await ProviderRepository(session).all()}

            for run in failed:
                entry = health.get(run.provider)
                consecutive = entry.consecutive_failures if entry else 1
                threshold = self.config.provider(run.provider).disable_after_consecutive_failures
                # Only escalate once the failure is persistent, not transient.
                if consecutive < max(2, threshold // 2):
                    continue
                title = f"Provider {run.provider} failing"
                detail = (
                    f"{consecutive} consecutive failures.\n"
                    f"Last error: {run.error}\n"
                    f"{'Provider has been auto-disabled.' if entry and entry.auto_disabled else ''}"
                )
                await notifier.send_admin_alert(f"provider_failure:{run.provider}", title, detail)
