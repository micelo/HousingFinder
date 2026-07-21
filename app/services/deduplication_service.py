"""Cross-provider deduplication.

The same flat is often advertised on several portals. We group listings so
the user is notified once per physical property, while keeping every
provider URL for reference.

Signals used, cheapest first:
  1. provider + provider_listing_id  (exact same record, handled upstream)
  2. canonical URL
  3. coarse fingerprint: street + postcode + rooms + rent bucket
  4. geographic proximity + rent + rooms
  5. title similarity

Image perceptual hashing is deliberately not implemented: it would mean
downloading every photo on every cycle, which is disproportionate load on
the providers for a marginal gain.
"""

from __future__ import annotations

import difflib
import re

from app.models.listing import Listing
from app.providers.base import RawListing
from app.services.distance_service import haversine_km

# Two listings within this distance may be the same building.
SAME_BUILDING_KM = 0.15
# Rents within this fraction are considered equal.
RENT_TOLERANCE = 0.05
TITLE_SIMILARITY_THRESHOLD = 0.82


def normalize_title(title: str) -> str:
    lowered = title.lower()
    lowered = re.sub(r"chf\s*[\d'’\s.]+", " ", lowered)
    lowered = re.sub(r"[^a-z0-9àâäéèêëïîôöùûüç]+", " ", lowered)
    return " ".join(lowered.split())


def title_similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, normalize_title(a), normalize_title(b)).ratio()


def _rents_match(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return False
    if a == 0 or b == 0:
        return a == b
    return abs(a - b) / max(a, b) <= RENT_TOLERANCE


def _rooms_match(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return True  # unknown never blocks a merge
    return abs(a - b) < 0.26


class DeduplicationService:
    """Decides whether an incoming listing is a duplicate of a stored one."""

    @staticmethod
    def _location_conflicts(incoming: RawListing, existing: Listing) -> bool:
        """True when both sides state a location and the two disagree.

        Without this, addressless listings ("auf Anfrage") from the same
        portal collapse into one another purely because their generic titles
        and rounded rents look alike.
        """
        if incoming.postal_code and existing.postal_code:
            if incoming.postal_code.strip() != existing.postal_code.strip():
                return True
        if incoming.city and existing.city:
            if incoming.city.strip().lower() != existing.city.strip().lower():
                return True
        return False

    def is_duplicate(self, incoming: RawListing, existing: Listing) -> bool:
        if existing.canonical_url == incoming.canonical_url:
            return True

        # Different town or postcode => different property, whatever else matches.
        if self._location_conflicts(incoming, existing):
            return False

        incoming_total = incoming.effective_total_cost()

        # Same building + same size + same price.
        if (
            incoming.latitude is not None
            and incoming.longitude is not None
            and existing.latitude is not None
            and existing.longitude is not None
        ):
            distance = haversine_km(
                incoming.latitude, incoming.longitude, existing.latitude, existing.longitude
            )
            if (
                distance <= SAME_BUILDING_KM
                and _rents_match(incoming_total, existing.total_monthly_cost_chf)
                and _rooms_match(incoming.room_count, existing.room_count)
            ):
                return True

        # Same normalized street address + postcode + price.
        if incoming.address and existing.address and incoming.postal_code == existing.postal_code:
            street_a = re.sub(r"[^a-z0-9]+", "", incoming.address.lower())
            street_b = re.sub(r"[^a-z0-9]+", "", existing.address.lower())
            if street_a and street_a == street_b and _rents_match(
                incoming_total, existing.total_monthly_cost_chf
            ):
                return True

        # Near-identical titles with matching price and rooms — but only when
        # the two are positively known to be in the same place. Titles alone
        # are far too weak: portals reuse wording like "3.5 Zimmer Wohnung".
        same_place = bool(
            (incoming.postal_code and existing.postal_code
             and incoming.postal_code.strip() == existing.postal_code.strip())
            or (incoming.city and existing.city
                and incoming.city.strip().lower() == existing.city.strip().lower())
        )
        if (
            same_place
            and _rents_match(incoming_total, existing.total_monthly_cost_chf)
            and _rooms_match(incoming.room_count, existing.room_count)
            and title_similarity(incoming.title, existing.title) >= TITLE_SIMILARITY_THRESHOLD
        ):
            return True

        return False

    def find_duplicate(self, incoming: RawListing, candidates: list[Listing]) -> Listing | None:
        for candidate in candidates:
            # A record from the same provider with the same id is an update,
            # not a cross-provider duplicate.
            if candidate.provider == incoming.provider and (
                candidate.provider_listing_id == incoming.provider_listing_id
            ):
                continue
            if self.is_duplicate(incoming, candidate):
                return candidate
        return None

    @staticmethod
    def merge_urls(existing: Listing, new_url: str) -> str:
        urls = [u for u in (existing.duplicate_urls or "").split("\n") if u.strip()]
        if new_url not in urls and new_url != existing.canonical_url:
            urls.append(new_url)
        return "\n".join(urls)
