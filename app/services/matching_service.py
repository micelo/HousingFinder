"""Mandatory filtering and 0-100 match scoring.

Guiding rule: a listing is never rejected because a field is *unknown*.
Rejection requires a known value that violates a mandatory criterion.
Unknown values simply earn no points, and are surfaced to the user as
"unknown" in the notification.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from app.config import AccommodationType, SearchFilters
from app.providers.base import RawListing
from app.services.distance_service import _normalize_town

# Score weights, summing to 100.
WEIGHT_PRICE = 30
WEIGHT_AVAILABILITY = 25
WEIGHT_DISTANCE = 20
WEIGHT_COMMUTE = 10
WEIGHT_TYPE = 5
WEIGHT_UTILITIES = 4
WEIGHT_STUDENT = 3
WEIGHT_VIRTUAL_VIEWING = 3


@dataclass(slots=True)
class MatchResult:
    matched: bool
    score: int
    rejection_reason: str | None = None
    unknown_fields: list[str] = field(default_factory=list)


def dates_overlap(
    listing_from: dt.date | None,
    listing_until: dt.date | None,
    wanted_from: dt.date,
    wanted_until: dt.date,
) -> bool:
    """True when the tenancy window can serve the wanted window at all.

    Unknown bounds are treated as open-ended, so missing data never rejects.
    """
    start = listing_from or dt.date.min
    end = listing_until or dt.date.max
    return start <= wanted_until and end >= wanted_from


class MatchingService:
    def __init__(self, filters: SearchFilters) -> None:
        self.filters = filters

    def evaluate(
        self,
        listing: RawListing,
        *,
        distance_km: float | None,
        commute_minutes: int | None,
        today: dt.date | None = None,
    ) -> MatchResult:
        today = today or dt.date.today()
        f = self.filters
        unknown: list[str] = []

        # ---- Mandatory: total monthly cost -------------------------------
        total = listing.effective_total_cost()
        if total is None:
            unknown.append("total_monthly_cost")
        elif total > f.max_total_rent_chf:
            return MatchResult(False, 0, f"rent {total:.0f} CHF exceeds {f.max_total_rent_chf:.0f} CHF")

        # ---- Mandatory: accommodation type -------------------------------
        if listing.property_type is None:
            unknown.append("property_type")
        elif listing.property_type not in f.accepted_types:
            return MatchResult(False, 0, f"type {listing.property_type} not accepted")
        else:
            if listing.property_type is AccommodationType.STUDIO and not f.include_studios:
                return MatchResult(False, 0, "studios excluded by config")
            shared = (
                AccommodationType.ROOM_IN_SHARED_FLAT,
                AccommodationType.SHARED_ACCOMMODATION,
            )
            if listing.property_type in shared and not f.include_shared_rooms:
                return MatchResult(False, 0, "shared accommodation excluded by config")

        # ---- Mandatory: room count ---------------------------------------
        # Shared rooms are exempt: a room in a 5-room flat is still one room.
        is_shared = listing.property_type in (
            AccommodationType.ROOM_IN_SHARED_FLAT,
            AccommodationType.SHARED_ACCOMMODATION,
        )
        if listing.room_count is None:
            unknown.append("room_count")
        elif not is_shared and not (f.min_rooms <= listing.room_count <= f.max_rooms):
            return MatchResult(
                False, 0, f"{listing.room_count:g} rooms outside {f.min_rooms:g}-{f.max_rooms:g}"
            )

        # ---- Mandatory: location -----------------------------------------
        location_ok, location_reason = self._location_ok(listing, distance_km)
        if not location_ok:
            return MatchResult(False, 0, location_reason)
        if distance_km is None:
            unknown.append("distance_to_epfl")

        # ---- Mandatory: not expired --------------------------------------
        if listing.available_until is not None and listing.available_until < today:
            return MatchResult(False, 0, "listing tenancy already ended")

        # ---- Mandatory: availability overlap -----------------------------
        if not dates_overlap(
            listing.available_from, listing.available_until, f.move_in_date, f.desired_move_out_date
        ):
            return MatchResult(
                False,
                0,
                f"availability {listing.available_from}..{listing.available_until} "
                f"misses {f.move_in_date}..{f.desired_move_out_date}",
            )
        if f.required_min_move_out_date and listing.available_until is not None:
            if listing.available_until < f.required_min_move_out_date:
                return MatchResult(False, 0, f"ends {listing.available_until}, before required minimum")

        if listing.available_from is None:
            unknown.append("available_from")
        if listing.available_until is None:
            unknown.append("available_until")
        if listing.furnished is None:
            unknown.append("furnished")

        # ---- Mandatory: furnished, only when explicitly required ---------
        if f.furnished_required is not None and listing.furnished is not None:
            if listing.furnished != f.furnished_required:
                return MatchResult(False, 0, f"furnished={listing.furnished}, wanted {f.furnished_required}")

        score = self._score(listing, total, distance_km, commute_minutes)
        return MatchResult(True, score, None, unknown)

    def _location_ok(self, listing: RawListing, distance_km: float | None) -> tuple[bool, str | None]:
        f = self.filters
        wanted = {_normalize_town(t) for t in f.locations}
        city = _normalize_town(listing.city or "")

        in_named_town = bool(city) and any(town in city or city in town for town in wanted)
        if in_named_town:
            # Still enforce the radius when we know where it is.
            if distance_km is not None and distance_km > f.epfl_radius_km:
                return False, f"{distance_km:.1f} km from EPFL exceeds {f.epfl_radius_km:g} km"
            return True, None

        if distance_km is not None:
            if distance_km <= f.epfl_radius_km and f.accept_any_town_within_radius:
                return True, None
            return False, f"{distance_km:.1f} km from EPFL exceeds {f.epfl_radius_km:g} km"

        # Unknown town and unknown distance: cannot confirm, so reject rather
        # than notify about a flat that may be anywhere in Switzerland.
        if not city:
            return False, "location unknown"
        return False, f"city {listing.city!r} outside configured locations"

    def _score(
        self,
        listing: RawListing,
        total: float | None,
        distance_km: float | None,
        commute_minutes: int | None,
    ) -> int:
        f = self.filters
        score = 0.0

        # Price: full marks at half the budget, zero at the cap.
        if total is not None:
            floor = f.max_total_rent_chf * 0.5
            if total <= floor:
                score += WEIGHT_PRICE
            else:
                span = f.max_total_rent_chf - floor
                ratio = (f.max_total_rent_chf - total) / span if span > 0 else 0
                score += WEIGHT_PRICE * max(0.0, min(1.0, ratio))

        # Availability: reaching the desired move-out date earns full marks.
        if listing.available_until is None:
            # Open-ended tenancies are the common, good case.
            score += WEIGHT_AVAILABILITY * 0.8
        elif listing.available_until >= f.desired_move_out_date:
            score += WEIGHT_AVAILABILITY
        else:
            wanted_days = max((f.desired_move_out_date - f.move_in_date).days, 1)
            got_days = max((listing.available_until - f.move_in_date).days, 0)
            score += WEIGHT_AVAILABILITY * min(1.0, got_days / wanted_days)

        # Distance: full marks within 2 km, tapering to zero at the radius.
        if distance_km is not None:
            if distance_km <= 2:
                score += WEIGHT_DISTANCE
            elif distance_km >= f.epfl_radius_km:
                score += 0
            else:
                span = f.epfl_radius_km - 2
                score += WEIGHT_DISTANCE * (1 - (distance_km - 2) / span) if span > 0 else 0

        # Commute
        if commute_minutes is not None:
            if commute_minutes <= 15:
                score += WEIGHT_COMMUTE
            elif commute_minutes >= f.max_commute_minutes:
                score += 0
            else:
                span = f.max_commute_minutes - 15
                score += WEIGHT_COMMUTE * (1 - (commute_minutes - 15) / span) if span > 0 else 0

        if listing.property_type is not None:
            score += WEIGHT_TYPE
        if listing.utilities_included:
            score += WEIGHT_UTILITIES
        if listing.student_friendly:
            score += WEIGHT_STUDENT
        if listing.virtual_viewing:
            score += WEIGHT_VIRTUAL_VIEWING

        return int(round(max(0.0, min(100.0, score))))
