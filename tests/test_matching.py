"""Mandatory filters, date overlap and match scoring."""

from __future__ import annotations

import datetime as dt

import pytest

from app.config import AccommodationType, SearchFilters
from app.services.matching_service import MatchingService, dates_overlap
from tests.conftest import make_listing

TODAY = dt.date(2026, 7, 21)


@pytest.fixture
def matcher(filters: SearchFilters) -> MatchingService:
    return MatchingService(filters)


def evaluate(matcher: MatchingService, listing, distance_km=1.5, commute=12):
    return matcher.evaluate(listing, distance_km=distance_km, commute_minutes=commute, today=TODAY)


# ---- mandatory: price -------------------------------------------------


def test_accepts_listing_within_budget(matcher):
    result = evaluate(matcher, make_listing())
    assert result.matched
    assert result.score > 0


def test_rejects_when_total_cost_exceeds_budget(matcher):
    # 1150 + 100 = 1250 > 1200 cap, even though base rent alone is under.
    listing = make_listing(monthly_base_rent_chf=1150.0, monthly_additional_costs_chf=100.0)
    result = evaluate(matcher, listing)
    assert not result.matched
    assert "exceeds" in result.rejection_reason


def test_accepts_exactly_at_budget(matcher):
    listing = make_listing(monthly_base_rent_chf=1200.0, monthly_additional_costs_chf=0.0)
    assert evaluate(matcher, listing).matched


def test_unknown_price_is_not_rejected_but_flagged(matcher):
    listing = make_listing(monthly_base_rent_chf=None, monthly_additional_costs_chf=None)
    result = evaluate(matcher, listing)
    assert result.matched
    assert "total_monthly_cost" in result.unknown_fields


# ---- mandatory: type and rooms ---------------------------------------


def test_rejects_unaccepted_property_type(matcher):
    result = evaluate(matcher, make_listing(property_type=AccommodationType.HOUSE))
    assert not result.matched
    assert "not accepted" in result.rejection_reason


def test_rejects_room_count_outside_range(matcher):
    result = evaluate(matcher, make_listing(property_type="apartment", room_count=4.5))
    assert not result.matched
    assert "rooms outside" in result.rejection_reason


def test_shared_room_exempt_from_room_count_limit(matcher):
    # A private room inside a 5-room flat is still one room for us.
    listing = make_listing(property_type=AccommodationType.ROOM_IN_SHARED_FLAT, room_count=5.0)
    assert evaluate(matcher, listing).matched


def test_shared_rooms_can_be_disabled(filters):
    filters = filters.model_copy(update={"include_shared_rooms": False})
    listing = make_listing(property_type=AccommodationType.SHARED_ACCOMMODATION, room_count=1.0)
    result = MatchingService(filters).evaluate(listing, distance_km=2, commute_minutes=10, today=TODAY)
    assert not result.matched


# ---- mandatory: location ---------------------------------------------


def test_rejects_listing_beyond_radius(matcher):
    listing = make_listing(city="Genève", postal_code="1200")
    result = evaluate(matcher, listing, distance_km=48.0)
    assert not result.matched
    assert "exceeds" in result.rejection_reason


def test_accepts_unlisted_town_within_radius(matcher):
    # accept_any_town_within_radius is true in the example config.
    listing = make_listing(city="Bussigny", postal_code="1030")
    assert evaluate(matcher, listing, distance_km=4.0).matched


def test_rejects_when_location_entirely_unknown(matcher):
    listing = make_listing(city=None, postal_code=None, latitude=None, longitude=None)
    result = evaluate(matcher, listing, distance_km=None)
    assert not result.matched
    assert result.rejection_reason == "location unknown"


# ---- mandatory: availability -----------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (dt.date(2026, 9, 1), dt.date(2026, 12, 31), True),
        (dt.date(2026, 8, 1), None, True),           # open-ended
        (None, None, True),                          # fully unknown
        (dt.date(2027, 3, 1), None, False),          # starts after we leave
        (None, dt.date(2026, 8, 1), False),          # ends before we arrive
    ],
)
def test_dates_overlap(start, end, expected):
    assert dates_overlap(start, end, dt.date(2026, 9, 1), dt.date(2026, 12, 31)) is expected


def test_rejects_expired_listing(matcher):
    listing = make_listing(available_until=dt.date(2026, 1, 31))
    result = evaluate(matcher, listing)
    assert not result.matched


def test_rejects_when_availability_misses_window(matcher):
    listing = make_listing(available_from=dt.date(2027, 5, 1), available_until=dt.date(2027, 12, 1))
    result = evaluate(matcher, listing)
    assert not result.matched
    assert "misses" in result.rejection_reason


def test_required_min_move_out_is_enforced_when_set(filters):
    filters = filters.model_copy(update={"required_min_move_out_date": dt.date(2026, 12, 31)})
    listing = make_listing(available_until=dt.date(2026, 11, 30))
    result = MatchingService(filters).evaluate(listing, distance_km=2, commute_minutes=10, today=TODAY)
    assert not result.matched
    assert "before required minimum" in result.rejection_reason


# ---- scoring ----------------------------------------------------------


def test_cheaper_listing_scores_higher(matcher):
    cheap = evaluate(matcher, make_listing(monthly_base_rent_chf=600.0, monthly_additional_costs_chf=0.0))
    pricey = evaluate(matcher, make_listing(monthly_base_rent_chf=1150.0, monthly_additional_costs_chf=0.0))
    assert cheap.score > pricey.score


def test_closer_listing_scores_higher(matcher):
    near = evaluate(matcher, make_listing(), distance_km=1.0)
    far = evaluate(matcher, make_listing(), distance_km=9.0)
    assert near.score > far.score


def test_reaching_desired_move_out_scores_higher(matcher):
    long_stay = evaluate(matcher, make_listing(available_until=dt.date(2027, 6, 30)))
    short_stay = evaluate(matcher, make_listing(available_until=dt.date(2026, 10, 15)))
    assert long_stay.score > short_stay.score


def test_score_is_bounded_0_100(matcher):
    best = make_listing(
        monthly_base_rent_chf=400.0,
        monthly_additional_costs_chf=0.0,
        available_until=dt.date(2028, 1, 1),
        utilities_included=True,
        student_friendly=True,
        virtual_viewing=True,
    )
    result = evaluate(matcher, best, distance_km=0.5, commute=5)
    assert 0 <= result.score <= 100
    assert result.score >= 90


def test_optional_fields_missing_does_not_reject(matcher):
    listing = make_listing(
        furnished=None, utilities_included=None, student_friendly=None, virtual_viewing=None
    )
    assert evaluate(matcher, listing).matched


def test_furnished_requirement_only_applies_when_configured(filters):
    filters = filters.model_copy(update={"furnished_required": True})
    matcher = MatchingService(filters)
    assert not matcher.evaluate(
        make_listing(furnished=False), distance_km=2, commute_minutes=10, today=TODAY
    ).matched
    # Unknown furnished status must still pass.
    assert matcher.evaluate(
        make_listing(furnished=None), distance_km=2, commute_minutes=10, today=TODAY
    ).matched
