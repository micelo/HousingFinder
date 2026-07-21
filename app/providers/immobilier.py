"""immobilier.ch provider — sitemap + schema.org structured data.

Access category: **structured data in public pages** (schema.org
`RealEstateListing` JSON-LD embedded in server-rendered detail pages),
discovered through the sitemap that robots.txt itself advertises
(`Sitemap: https://www.immobilier.ch/fr/sitemap`).

robots.txt notes (verified 2026-07): the disallow list covers sign-in,
favourites, error pages, `/*/carte/` map views and a few query parameters
(`clrs`, `gr`, `v=m`, `radius`). Listing detail pages and the sitemaps are
not disallowed. We only fetch the rents sitemap and detail pages, and we
never pass the disallowed parameters.

The search results page is client-rendered, so it is deliberately not used:
that would require a headless browser for no benefit, since the sitemap
already enumerates listings and the detail pages carry richer data.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any

from bs4 import BeautifulSoup

from app.config import AccommodationType, AppConfig, ProviderConfig, SearchFilters
from app.http import HttpFetcher
from app.logging import get_logger
from app.providers.base import BaseProvider, RawListing

logger = get_logger(__name__)

BASE = "https://www.immobilier.ch"
SITEMAP_URL = f"{BASE}/sitemap/rents.xml"

# Slug fragments in the detail URL that indicate the accommodation kind.
TYPE_SLUGS: list[tuple[str, AccommodationType]] = [
    ("logement-meuble", AccommodationType.APARTMENT),
    ("appartement", AccommodationType.APARTMENT),
    ("studio", AccommodationType.STUDIO),
    ("chambre", AccommodationType.ROOM_IN_SHARED_FLAT),
    ("colocation", AccommodationType.SHARED_ACCOMMODATION),
    ("maison", AccommodationType.HOUSE),
]

# Non-residential slugs we never want to fetch.
EXCLUDED_SLUGS = (
    "bureau",
    "commercial",
    "commerce",
    "industrie",
    "place-parc",
    "parking",
    "garage",
    "depot",
    "terrain",
)


class ImmobilierChProvider(BaseProvider):
    name = "immobilier_ch"
    allowed_hosts = {"www.immobilier.ch"}

    def __init__(
        self,
        app_config: AppConfig,
        provider_config: ProviderConfig,
        *,
        fetcher: HttpFetcher | None = None,
    ) -> None:
        super().__init__(app_config, provider_config)
        self._fetcher = fetcher or HttpFetcher(
            user_agent=app_config.user_agent,
            allowed_hosts=self.allowed_hosts,
            requests_per_minute=provider_config.requests_per_minute,
            timeout_seconds=app_config.http_timeout_seconds,
            # The rents sitemap is ~16 MB, well over the global default.
            max_response_bytes=provider_config.max_response_bytes or 48 * 1024 * 1024,
        )
        # Detail pages fetched per cycle; keeps load on the site bounded.
        self.max_detail_pages: int = int(provider_config.options.get("max_detail_pages", 25))
        self.parse_failures = 0

    async def aclose(self) -> None:
        await self._fetcher.aclose()

    async def search(self, filters: SearchFilters) -> list[RawListing]:
        sitemap = await self._fetcher.get_text(SITEMAP_URL)
        urls = self._select_urls(sitemap, filters)
        logger.info("immobilier.sitemap", candidates=len(urls))

        listings: list[RawListing] = []
        for url in urls[: self.max_detail_pages]:
            try:
                html = await self._fetcher.get_text(url)
                listing = self.parse_detail(html, url)
                if listing is not None:
                    listings.append(listing)
            except Exception as exc:  # one bad page must not kill the provider
                self.parse_failures += 1
                logger.warning("immobilier.detail.failed", url=url, error=str(exc))

        self.requests_made = self._fetcher.requests_made
        return listings

    async def get_listing_details(self, external_id: str) -> RawListing | None:
        # external_id is the full canonical URL path for this provider.
        url = external_id if external_id.startswith("https://") else f"{BASE}{external_id}"
        html = await self._fetcher.get_text(url)
        return self.parse_detail(html, url)

    def _select_urls(self, sitemap_xml: str, filters: SearchFilters) -> list[str]:
        """Pick residential rental detail URLs in the configured towns."""
        towns = {self._slugify(t) for t in filters.locations}
        urls: list[str] = []
        for loc in re.findall(r"<loc>([^<]+)</loc>", sitemap_xml):
            # Detail URLs end in a numeric listing id; category pages do not.
            if not re.search(r"-\d{5,}$", loc):
                continue
            lowered = loc.lower()
            if any(bad in lowered for bad in EXCLUDED_SLUGS):
                continue
            if towns and not any(town in lowered for town in towns):
                continue
            urls.append(loc)
        return urls

    def parse_detail(self, html: str, url: str) -> RawListing | None:
        """Extract a RawListing from a detail page's JSON-LD.

        Kept free of network access so parser tests can run against stored
        HTML fixtures.
        """
        data = self._extract_real_estate_ld(html)
        if data is None:
            return None

        about = data.get("about") or {}
        offers = data.get("offers") or {}
        address = about.get("address") or {}
        geo = about.get("geo") or {}

        listing_id = str(data.get("sku") or "").strip()
        if not listing_id:
            match = re.search(r"-(\d{5,})$", url)
            listing_id = match.group(1) if match else url.rsplit("/", 1)[-1]

        base_rent = self._to_float(offers.get("price"))
        # Charges are only published inside the title, e.g. "(+ 210.- charges)".
        charges = self._parse_charges(str(data.get("name") or ""))

        title = str(data.get("name") or about.get("name") or "immobilier.ch listing").strip()

        images: list[str] = []
        image_field = data.get("image")
        for candidate in image_field if isinstance(image_field, list) else [image_field]:
            if isinstance(candidate, str) and candidate.startswith("http"):
                # Skip the placeholder the site serves before images load.
                if "loading/newthumbnail" in candidate:
                    continue
                images.append(candidate)

        seller = offers.get("seller") or {}

        return RawListing(
            provider=self.name,
            provider_listing_id=listing_id,
            canonical_url=str(data.get("url") or url),
            title=title[:500],
            description=str(data.get("description") or "") or None,
            monthly_base_rent_chf=base_rent,
            monthly_additional_costs_chf=charges,
            total_monthly_cost_chf=(base_rent + charges) if base_rent is not None and charges else base_rent,
            property_type=self._property_type(url, title),
            room_count=self._to_float(about.get("numberOfRooms")),
            furnished="meuble" in url.lower() or None,
            available_from=self._to_date(offers.get("availabilityStarts")),
            address=str(address.get("streetAddress") or "") or None,
            postal_code=str(address.get("postalCode") or "") or None,
            city=str(address.get("addressLocality") or "") or None,
            latitude=self._to_float(geo.get("latitude")),
            longitude=self._to_float(geo.get("longitude")),
            # The site publishes rent and charges separately, so utilities are extra.
            utilities_included=False if charges else None,
            contact_name=str(seller.get("name") or (data.get("brand") or {}).get("name") or "") or None,
            contact_method=str(seller.get("telephone") or "") or None,
            image_urls=images[:6],
            published_at=self._to_datetime(data.get("datePosted")),
        )

    @staticmethod
    def _extract_real_estate_ld(html: str) -> dict[str, Any] | None:
        soup = BeautifulSoup(html, "lxml")
        for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
            text = tag.string or tag.get_text() or ""
            try:
                parsed = json.loads(text.strip())
            except (json.JSONDecodeError, ValueError):
                continue
            candidates = parsed if isinstance(parsed, list) else [parsed]
            for candidate in candidates:
                if isinstance(candidate, dict) and candidate.get("@type") == "RealEstateListing":
                    return candidate
        return None

    @staticmethod
    def _parse_charges(name: str) -> float | None:
        """Read '(+ 210.- charges)' out of the listing name."""
        match = re.search(r"\+\s*([\d'’\s]+)\.?-?\s*(?:de\s+)?charges", name, re.IGNORECASE)
        if not match:
            return None
        digits = re.sub(r"[^\d]", "", match.group(1))
        return float(digits) if digits else None

    @staticmethod
    def _property_type(url: str, title: str) -> AccommodationType | None:
        haystack = f"{url} {title}".lower()
        # "studio" must win over "appartement" when both appear.
        if "studio" in haystack:
            return AccommodationType.STUDIO
        for slug, kind in TYPE_SLUGS:
            if slug in haystack:
                return kind
        return None

    @staticmethod
    def _slugify(value: str) -> str:
        normalized = (
            value.lower()
            .replace("è", "e").replace("é", "e").replace("ê", "e")
            .replace("à", "a").replace("â", "a")
            .replace("ô", "o").replace("û", "u").replace("ç", "c")
        )
        return re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")

    @staticmethod
    def _to_float(value: Any) -> float | None:
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _to_date(value: Any) -> dt.date | None:
        if not value or not isinstance(value, str):
            return None
        try:
            return dt.date.fromisoformat(value[:10])
        except ValueError:
            return None

    @staticmethod
    def _to_datetime(value: Any) -> dt.datetime | None:
        if not value or not isinstance(value, str):
            return None
        try:
            return dt.datetime.fromisoformat(value[:10]).replace(tzinfo=dt.UTC)
        except ValueError:
            return None
