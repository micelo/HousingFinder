"""Cross-provider deduplication."""

from __future__ import annotations

from app.models.listing import Listing
from app.services.deduplication_service import DeduplicationService, title_similarity
from tests.conftest import make_listing


def stored(**overrides) -> Listing:
    base = {
        "id": 1,
        "provider": "immobilier_ch",
        "provider_listing_id": "555",
        "canonical_url": "https://www.immobilier.ch/fr/louer/x-555",
        "title": "Bright studio near EPFL",
        "total_monthly_cost_chf": 1000.0,
        "room_count": 1.0,
        "address": "Route Cantonale 1",
        "postal_code": "1015",
        "city": "Ecublens",
        "latitude": 46.5210,
        "longitude": 6.5660,
        "content_hash": "x",
    }
    base.update(overrides)
    return Listing(**base)


def test_same_canonical_url_is_duplicate():
    service = DeduplicationService()
    incoming = make_listing(canonical_url="https://flatfox.ch/en/flat/a/1/")
    assert service.is_duplicate(incoming, stored(canonical_url="https://flatfox.ch/en/flat/a/1/"))


def test_same_building_same_price_same_rooms_is_duplicate():
    service = DeduplicationService()
    # Same flat on another portal: coordinates a few metres apart.
    incoming = make_listing(latitude=46.52105, longitude=6.56605, title="Studio lumineux proche EPFL")
    assert service.is_duplicate(incoming, stored())


def test_same_address_and_price_is_duplicate_despite_formatting():
    service = DeduplicationService()
    incoming = make_listing(
        address="route cantonale 1", latitude=None, longitude=None, title="Completely different wording"
    )
    assert service.is_duplicate(incoming, stored())


def test_similar_title_with_matching_price_is_duplicate():
    service = DeduplicationService()
    incoming = make_listing(
        address=None, postal_code=None, latitude=None, longitude=None, title="Bright studio near EPFL!"
    )
    assert service.is_duplicate(incoming, stored())


def test_different_price_is_not_duplicate():
    service = DeduplicationService()
    # Same building but nearly double the rent: a different flat.
    incoming = make_listing(monthly_base_rent_chf=1900.0, monthly_additional_costs_chf=0.0)
    assert not service.is_duplicate(incoming, stored())


def test_different_rooms_is_not_duplicate():
    service = DeduplicationService()
    incoming = make_listing(room_count=4.0, title="Different flat entirely", address=None)
    assert not service.is_duplicate(incoming, stored(room_count=1.0))


def test_find_duplicate_skips_same_provider_record():
    """A record from the same provider/id is an update, not a duplicate."""
    service = DeduplicationService()
    incoming = make_listing(provider="flatfox", provider_listing_id="1001")
    same = stored(provider="flatfox", provider_listing_id="1001")
    assert service.find_duplicate(incoming, [same]) is None


def test_merge_urls_keeps_every_provider_link():
    service = DeduplicationService()
    existing = stored(duplicate_urls=None)
    existing.duplicate_urls = service.merge_urls(existing, "https://flatfox.ch/en/flat/a/1/")
    existing.duplicate_urls = service.merge_urls(existing, "https://newhome.ch/x/2")
    # Re-adding an existing URL must not duplicate it.
    existing.duplicate_urls = service.merge_urls(existing, "https://flatfox.ch/en/flat/a/1/")

    urls = existing.duplicate_urls.split("\n")
    assert urls == ["https://flatfox.ch/en/flat/a/1/", "https://newhome.ch/x/2"]


def test_merge_urls_ignores_the_canonical_url():
    service = DeduplicationService()
    existing = stored()
    assert service.merge_urls(existing, existing.canonical_url) == ""


def test_title_similarity_ignores_price_noise():
    a = "Appartement 2 pièces - CHF 1'100.-/mois"
    b = "Appartement 2 pièces - CHF 1'150.-/mois"
    assert title_similarity(a, b) > 0.9


# ---- regression: over-merging of addressless listings ------------------
# Live data showed unrelated flats in different towns being merged because
# both lacked a street address and had similar generic titles.


def test_different_towns_are_never_merged():
    service = DeduplicationService()
    incoming = make_listing(
        title="3.5 Zimmer Wohnung", address=None, postal_code="8804", city="Au ZH",
        latitude=None, longitude=None,
    )
    existing = stored(
        title="3.5 Zimmer Wohnung", address=None, postal_code="4450", city="Sissach",
        latitude=None, longitude=None,
    )
    assert not service.is_duplicate(incoming, existing)


def test_different_postcode_wins_over_matching_coordinates():
    service = DeduplicationService()
    incoming = make_listing(postal_code="1000", city="Lausanne")
    existing = stored(postal_code="1015", city="Lausanne")
    assert not service.is_duplicate(incoming, existing)


def test_generic_title_without_any_location_is_not_merged():
    """No address, no postcode, no city: too little evidence to merge."""
    service = DeduplicationService()
    incoming = make_listing(
        title="Wohnung auf Anfrage", address=None, postal_code=None, city=None,
        latitude=None, longitude=None,
    )
    existing = stored(
        title="Wohnung auf Anfrage", address=None, postal_code=None, city=None,
        latitude=None, longitude=None,
    )
    assert not service.is_duplicate(incoming, existing)


def test_same_town_similar_title_still_merges():
    """The legitimate cross-portal case must keep working."""
    service = DeduplicationService()
    incoming = make_listing(
        title="Bright studio near EPFL", address=None, postal_code="1015", city="Ecublens",
        latitude=None, longitude=None,
    )
    assert service.is_duplicate(incoming, stored(postal_code="1015", city="Ecublens"))
