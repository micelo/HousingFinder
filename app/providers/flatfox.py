"""Flatfox provider — public JSON API.

Access category: **public JSON API** (no key, no authentication).
Endpoint: https://flatfox.ch/api/v1/public-listing/
robots.txt permits everything except /admin/, /cockpit/, /partner/ and
friends; the API path is not disallowed.

Verified behaviour (2026-07): the endpoint ignores all filter/query
parameters and returns the complete public set ordered by `pk` ascending,
so the newest listings sit at the tail. We therefore page *backwards* from
the end and stop at the highest `pk` we already stored. That costs a couple
of requests per cycle instead of walking all ~35k rows.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from app.config import AccommodationType, AppConfig, ProviderConfig, SearchFilters
from app.http import HttpFetcher
from app.logging import get_logger
from app.providers.base import BaseProvider, RawListing

logger = get_logger(__name__)

API_URL = "https://flatfox.ch/api/v1/public-listing/"
WEB_BASE = "https://flatfox.ch"
PAGE_SIZE = 100

# Only these categories are residential. An allowlist rather than a
# blocklist: live data showed INDUSTRY (offices, storage rooms, shops)
# leaking through a blocklist and being scored as cheap "housing".
HOUSING_CATEGORIES = {"APARTMENT", "HOUSE", "SHARED"}

# Flatfox object_type -> our accommodation taxonomy. Types absent from this
# map are not ingested at all, so a new Flatfox type cannot silently become
# an untyped listing that bypasses the accommodation-type filter.
OBJECT_TYPE_MAP = {
    # APARTMENT category
    "APARTMENT": AccommodationType.APARTMENT,
    "ATTIC_FLAT": AccommodationType.APARTMENT,
    "DUPLEX": AccommodationType.APARTMENT,
    "FURNISHED_FLAT": AccommodationType.APARTMENT,
    "LOFT": AccommodationType.APARTMENT,
    "PENTHOUSE": AccommodationType.APARTMENT,
    "ROOF_FLAT": AccommodationType.APARTMENT,
    "TERRACE_FLAT": AccommodationType.APARTMENT,
    "STUDIO": AccommodationType.STUDIO,
    "SINGLE_ROOM": AccommodationType.ROOM_IN_SHARED_FLAT,
    "ATTIC_ROOM": AccommodationType.ROOM_IN_SHARED_FLAT,
    # SHARED category
    "SHARED_FLAT": AccommodationType.SHARED_ACCOMMODATION,
    # HOUSE category
    "HOUSE": AccommodationType.HOUSE,
    "SINGLE_HOUSE": AccommodationType.HOUSE,
    "ROW_HOUSE": AccommodationType.HOUSE,
    "SEMI_DETACHED_HOUSE": AccommodationType.HOUSE,
    "DUPLEX_HOUSE": AccommodationType.HOUSE,
    "MULTI_FAMILY_HOUSE": AccommodationType.HOUSE,
    "CHALET": AccommodationType.HOUSE,
    "VILLA": AccommodationType.HOUSE,
}


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_date(value: Any) -> dt.date | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _to_datetime(value: Any) -> dt.datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone(dt.UTC) if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


class FlatfoxProvider(BaseProvider):
    name = "flatfox"
    allowed_hosts = {"flatfox.ch"}

    def __init__(
        self,
        app_config: AppConfig,
        provider_config: ProviderConfig,
        *,
        fetcher: HttpFetcher | None = None,
        high_water_mark: int = 0,
    ) -> None:
        super().__init__(app_config, provider_config)
        self._fetcher = fetcher or HttpFetcher(
            user_agent=app_config.user_agent,
            allowed_hosts=self.allowed_hosts,
            requests_per_minute=provider_config.requests_per_minute,
            timeout_seconds=app_config.http_timeout_seconds,
            max_response_bytes=app_config.max_response_bytes,
        )
        # Highest provider pk already stored; drives incremental paging.
        self.high_water_mark = high_water_mark
        self.max_seen_pk = high_water_mark

    async def aclose(self) -> None:
        await self._fetcher.aclose()

    async def search(self, filters: SearchFilters) -> list[RawListing]:
        first = await self._fetcher.get_json(API_URL, params={"limit": 1, "offset": 0})
        if not isinstance(first, dict):
            raise ValueError("flatfox: unexpected API payload, expected an object")
        count = int(first.get("count") or 0)
        if count == 0:
            return []

        results: list[RawListing] = []
        pages = 0
        offset = max(0, count - PAGE_SIZE)
        seen_older_than_mark = False

        while pages < self.config.max_pages and not seen_older_than_mark:
            payload = await self._fetcher.get_json(API_URL, params={"limit": PAGE_SIZE, "offset": offset})
            if not isinstance(payload, dict):
                break
            rows = payload.get("results") or []
            if not rows:
                break

            for row in rows:
                pk = row.get("pk")
                if not isinstance(pk, int):
                    continue
                self.max_seen_pk = max(self.max_seen_pk, pk)
                if pk <= self.high_water_mark:
                    # Everything below this point was handled in an earlier cycle.
                    seen_older_than_mark = True
                    continue
                listing = self._parse(row)
                if listing is not None:
                    results.append(listing)

            pages += 1
            if offset == 0:
                break
            offset = max(0, offset - PAGE_SIZE)

        self.requests_made = self._fetcher.requests_made
        logger.info(
            "flatfox.search.done",
            total_count=count,
            pages=pages,
            parsed=len(results),
            high_water_mark=self.high_water_mark,
            new_high_water_mark=self.max_seen_pk,
        )
        return results

    async def get_listing_details(self, external_id: str) -> RawListing | None:
        payload = await self._fetcher.get_json(f"{API_URL}{external_id}/")
        if not isinstance(payload, dict):
            return None
        return self._parse(payload)

    def _parse(self, row: dict[str, Any]) -> RawListing | None:
        """Map one API row onto RawListing. Returns None for non-housing rows."""
        if row.get("offer_type") != "RENT":
            return None
        if row.get("object_category") not in HOUSING_CATEGORIES:
            return None
        if row.get("status") not in (None, "act"):
            return None

        pk = row.get("pk")
        if pk is None:
            return None

        # Unclassifiable object types are dropped rather than stored untyped:
        # an untyped listing would skip the accommodation-type filter.
        object_type = row.get("object_type") or ""
        property_type = OBJECT_TYPE_MAP.get(object_type)
        if property_type is None:
            logger.debug("flatfox.unmapped_object_type", object_type=object_type, pk=pk)
            return None

        url_path = row.get("url") or row.get("short_url") or f"/{pk}/"
        canonical_url = f"{WEB_BASE}{url_path}"

        rent_net = _to_float(row.get("rent_net"))
        rent_charges = _to_float(row.get("rent_charges"))
        rent_gross = _to_float(row.get("rent_gross"))
        price_display = _to_float(row.get("price_display"))

        # rent_gross already includes charges; fall back to the displayed price.
        total = rent_gross
        if total is None and rent_net is not None:
            total = rent_net + (rent_charges or 0.0)
        if total is None:
            total = price_display

        rooms = _to_float(row.get("number_of_rooms"))
        shared = object_type in ("SHARED_FLAT", "SINGLE_ROOM", "ATTIC_ROOM")

        title = (
            row.get("public_title")
            or row.get("short_title")
            or row.get("description_title")
            or f"Flatfox listing {pk}"
        )

        images: list[str] = []
        cover = row.get("cover_image") or {}
        if isinstance(cover, dict) and cover.get("url"):
            images.append(self._absolute(str(cover["url"])))
        for image in row.get("images") or []:
            if isinstance(image, dict) and image.get("url"):
                absolute = self._absolute(str(image["url"]))
                if absolute not in images:
                    images.append(absolute)

        # moving_date is only a real date when moving_date_type == "dat";
        # other values ("imm" immediately, "agr" by agreement) carry no date.
        available_from = _to_date(row.get("moving_date")) if row.get("moving_date_type") == "dat" else None
        if row.get("moving_date_type") == "imm" and available_from is None:
            available_from = dt.date.today()

        return RawListing(
            provider=self.name,
            provider_listing_id=str(pk),
            canonical_url=canonical_url,
            title=str(title)[:500],
            description=row.get("description"),
            monthly_base_rent_chf=rent_net,
            monthly_additional_costs_chf=rent_charges,
            total_monthly_cost_chf=total,
            property_type=property_type,
            room_count=rooms,
            shared_accommodation=shared or None,
            private_room=True if object_type in ("SINGLE_ROOM", "ATTIC_ROOM") else None,
            furnished=row.get("is_furnished") if isinstance(row.get("is_furnished"), bool) else None,
            available_from=available_from,
            address=row.get("public_address") or row.get("street"),
            postal_code=str(row["zipcode"]) if row.get("zipcode") else None,
            city=row.get("city"),
            latitude=_to_float(row.get("latitude")),
            longitude=_to_float(row.get("longitude")),
            # rent_gross including charges means utilities are folded into the price.
            utilities_included=True if (rent_gross is not None and rent_charges) else None,
            virtual_viewing=bool(row.get("tour_url") or row.get("video_url") or row.get("live_viewing_url"))
            or None,
            contact_name=(row.get("agency") or {}).get("name") if isinstance(row.get("agency"), dict) else None,
            contact_method=canonical_url,
            image_urls=images[:6],
            published_at=_to_datetime(row.get("published") or row.get("created")),
        )

    @staticmethod
    def _absolute(url: str) -> str:
        if url.startswith("http"):
            return url
        return f"{WEB_BASE}{url}"
