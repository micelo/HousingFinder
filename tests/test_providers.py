"""Provider parser tests against stored fixtures.

These never touch the network: the Flatfox API is mocked with respx and the
immobilier.ch parser runs against saved HTML. A layout change on either site
shows up here as a failing parse.
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from app.config import AccommodationType, AppConfig, ProviderConfig
from app.http import BlockedRequestError, HttpFetcher
from app.providers.flatfox import FlatfoxProvider
from app.providers.immobilier import ImmobilierChProvider
from tests.conftest import FIXTURES


def _fetcher(hosts: set[str]) -> HttpFetcher:
    # respx intercepts the transport, so no real request is made.
    return HttpFetcher(
        user_agent="test",
        allowed_hosts=hosts,
        requests_per_minute=6000,
        client=httpx.AsyncClient(timeout=5),
    )


# ---- Flatfox ----------------------------------------------------------


@pytest.fixture
def flatfox_page() -> dict:
    return json.loads((FIXTURES / "flatfox_page.json").read_text(encoding="utf-8"))


def test_flatfox_parses_apartment(app_config: AppConfig, provider_config, flatfox_page):
    provider = FlatfoxProvider(app_config, provider_config, fetcher=_fetcher({"flatfox.ch"}))
    rows = [r for r in flatfox_page["results"] if r.get("object_type") == "APARTMENT"]
    listing = provider._parse(rows[0])

    assert listing is not None
    assert listing.provider == "flatfox"
    assert listing.canonical_url.startswith("https://flatfox.ch/")
    assert listing.property_type is AccommodationType.APARTMENT
    assert listing.provider_listing_id == str(rows[0]["pk"])


def test_flatfox_skips_non_housing_categories(app_config, provider_config, flatfox_page):
    provider = FlatfoxProvider(app_config, provider_config, fetcher=_fetcher({"flatfox.ch"}))
    parked = [r for r in flatfox_page["results"] if r.get("object_category") == "PARK"]
    assert parked, "fixture should contain a parking row"
    assert provider._parse(parked[0]) is None


def test_flatfox_skips_non_rent_offers(app_config, provider_config, flatfox_page):
    provider = FlatfoxProvider(app_config, provider_config, fetcher=_fetcher({"flatfox.ch"}))
    row = dict(flatfox_page["results"][0], offer_type="BUY")
    assert provider._parse(row) is None


def test_flatfox_moving_date_only_used_when_typed_as_date(app_config, provider_config, flatfox_page):
    provider = FlatfoxProvider(app_config, provider_config, fetcher=_fetcher({"flatfox.ch"}))
    row = dict(
        flatfox_page["results"][0],
        object_type="APARTMENT",
        object_category="APARTMENT",
        offer_type="RENT",
        moving_date="2026-09-01",
        moving_date_type="agr",  # "by agreement" carries no real date
    )
    assert provider._parse(row).available_from is None

    row["moving_date_type"] = "dat"
    assert provider._parse(row).available_from is not None


def test_flatfox_derives_total_from_net_plus_charges(app_config, provider_config, flatfox_page):
    provider = FlatfoxProvider(app_config, provider_config, fetcher=_fetcher({"flatfox.ch"}))
    row = dict(
        flatfox_page["results"][0],
        object_type="STUDIO",
        object_category="APARTMENT",
        offer_type="RENT",
        rent_net=900,
        rent_charges=120,
        rent_gross=None,
        price_display=None,
    )
    assert provider._parse(row).effective_total_cost() == 1020


@respx.mock
async def test_flatfox_search_walks_tail_and_respects_high_water_mark(
    app_config, provider_config, flatfox_page
):
    """Only listings newer than the cursor are returned."""
    rows = [
        {**flatfox_page["results"][0], "pk": pk, "object_type": "APARTMENT",
         "object_category": "APARTMENT", "offer_type": "RENT", "status": "act"}
        for pk in (100, 101, 102)
    ]
    respx.get("https://flatfox.ch/api/v1/public-listing/").mock(
        return_value=httpx.Response(200, json={"count": 3, "results": rows})
    )

    provider = FlatfoxProvider(
        app_config, provider_config, fetcher=_fetcher({"flatfox.ch"}), high_water_mark=101
    )
    found = await provider.search(app_config.search)

    assert [listing.provider_listing_id for listing in found] == ["102"]
    assert provider.max_seen_pk == 102


@respx.mock
async def test_flatfox_raises_on_block(app_config, provider_config):
    respx.get("https://flatfox.ch/api/v1/public-listing/").mock(return_value=httpx.Response(403))
    provider = FlatfoxProvider(app_config, provider_config, fetcher=_fetcher({"flatfox.ch"}))
    with pytest.raises(BlockedRequestError):
        await provider.search(app_config.search)


# ---- immobilier.ch ----------------------------------------------------


@pytest.fixture
def immobilier_html() -> str:
    return (FIXTURES / "immobilier_detail.html").read_text(encoding="utf-8")


def test_immobilier_parses_jsonld(app_config, provider_config, immobilier_html):
    provider = ImmobilierChProvider(app_config, provider_config, fetcher=_fetcher({"www.immobilier.ch"}))
    url = (
        "https://www.immobilier.ch/fr/louer/appartement/neuchatel/neuchatel/"
        "offidus-regie-immobiliere-124/00215-appartement-3-pieces-rue-parcs-71-neuchatel-1539026"
    )
    listing = provider.parse_detail(immobilier_html, url)

    assert listing is not None
    assert listing.provider_listing_id == "1539026"
    assert listing.monthly_base_rent_chf == 1100.0
    # Charges are only published inside the title text.
    assert listing.monthly_additional_costs_chf == 210.0
    assert listing.effective_total_cost() == 1310.0
    assert listing.room_count == 3.0
    assert listing.city == "Neuchâtel"
    assert listing.postal_code == "2000"
    assert listing.latitude == pytest.approx(46.9925207)
    assert listing.property_type is AccommodationType.APARTMENT


def test_immobilier_returns_none_without_jsonld(app_config, provider_config):
    provider = ImmobilierChProvider(app_config, provider_config, fetcher=_fetcher({"www.immobilier.ch"}))
    assert provider.parse_detail("<html><body>no data</body></html>", "https://www.immobilier.ch/x-12345") is None


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Appartement 3 pièces - CHF 1'100.-/mois (+ 210.- charges)", 210.0),
        ("Studio - CHF 900.-/mois (+ 80.- de charges)", 80.0),
        ("Appartement 2 pièces - CHF 1'000.-/mois", None),
    ],
)
def test_immobilier_charge_parsing(name, expected):
    assert ImmobilierChProvider._parse_charges(name) == expected


def test_immobilier_sitemap_filters_to_configured_towns(app_config, provider_config):
    provider = ImmobilierChProvider(app_config, provider_config, fetcher=_fetcher({"www.immobilier.ch"}))
    sitemap = """<urlset>
      <url><loc>https://www.immobilier.ch/fr/louer/appartement/vaud/lausanne/agence-1/00001-appartement-lausanne-1111111</loc></url>
      <url><loc>https://www.immobilier.ch/fr/louer/bureau/vaud/lausanne/agence-1/00002-bureau-lausanne-2222222</loc></url>
      <url><loc>https://www.immobilier.ch/fr/louer/appartement/geneve/geneve/agence-2/00003-appartement-geneve-3333333</loc></url>
      <url><loc>https://www.immobilier.ch/fr/louer/appartement/vaud/lausanne</loc></url>
    </urlset>"""

    urls = provider._select_urls(sitemap, app_config.search)

    # Only the Lausanne residential detail page survives.
    assert len(urls) == 1
    assert urls[0].endswith("1111111")


def test_immobilier_studio_beats_appartement_in_type_detection():
    kind = ImmobilierChProvider._property_type(
        "https://www.immobilier.ch/fr/louer/appartement/vaud/lausanne/x-1", "Studio meublé"
    )
    assert kind is AccommodationType.STUDIO


# ---- regression: non-residential listings must never be ingested -------
# Live data showed INDUSTRY-category rows (offices, storage rooms, shops)
# being stored untyped and then scored as very cheap "housing".


@pytest.mark.parametrize("category", ["INDUSTRY", "PARK", "GASTRO", "PROPERTY"])
def test_flatfox_rejects_non_residential_categories(app_config, provider_config, flatfox_page, category):
    provider = FlatfoxProvider(app_config, provider_config, fetcher=_fetcher({"flatfox.ch"}))
    row = dict(
        flatfox_page["results"][0],
        offer_type="RENT",
        object_category=category,
        object_type="STORAGE_ROOM",
        status="act",
    )
    assert provider._parse(row) is None


def test_flatfox_rejects_unmapped_object_type(app_config, provider_config, flatfox_page):
    """An unknown type is dropped, not stored untyped."""
    provider = FlatfoxProvider(app_config, provider_config, fetcher=_fetcher({"flatfox.ch"}))
    row = dict(
        flatfox_page["results"][0],
        offer_type="RENT",
        object_category="APARTMENT",
        object_type="SOME_NEW_TYPE_FLATFOX_ADDED",
        status="act",
    )
    assert provider._parse(row) is None


@pytest.mark.parametrize(
    ("category", "object_type", "expected"),
    [
        ("APARTMENT", "APARTMENT", AccommodationType.APARTMENT),
        ("APARTMENT", "STUDIO", AccommodationType.STUDIO),
        ("APARTMENT", "SINGLE_ROOM", AccommodationType.ROOM_IN_SHARED_FLAT),
        ("SHARED", "SHARED_FLAT", AccommodationType.SHARED_ACCOMMODATION),
        ("HOUSE", "SINGLE_HOUSE", AccommodationType.HOUSE),
    ],
)
def test_flatfox_maps_residential_types(
    app_config, provider_config, flatfox_page, category, object_type, expected
):
    provider = FlatfoxProvider(app_config, provider_config, fetcher=_fetcher({"flatfox.ch"}))
    row = dict(
        flatfox_page["results"][0],
        offer_type="RENT", object_category=category, object_type=object_type, status="act",
    )
    listing = provider._parse(row)
    assert listing is not None
    assert listing.property_type is expected
