"""Provider adapter interface and the normalized listing each one emits."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field, field_validator

from app.config import AccommodationType, AppConfig, ProviderConfig, SearchFilters


class RawListing(BaseModel):
    """Provider-agnostic listing.

    Every field except the identity ones is optional: a provider must never
    invent data. `None` means "unknown", which the matcher treats differently
    from a known-bad value.
    """

    provider: str
    provider_listing_id: str
    canonical_url: str
    title: str
    description: str | None = None

    monthly_base_rent_chf: float | None = None
    monthly_additional_costs_chf: float | None = None
    total_monthly_cost_chf: float | None = None
    deposit_chf: float | None = None

    property_type: AccommodationType | None = None
    room_count: float | None = None
    shared_accommodation: bool | None = None
    private_room: bool | None = None
    furnished: bool | None = None

    available_from: dt.date | None = None
    available_until: dt.date | None = None
    minimum_rental_months: int | None = None
    maximum_rental_months: int | None = None

    address: str | None = None
    postal_code: str | None = None
    city: str | None = None
    latitude: float | None = None
    longitude: float | None = None

    utilities_included: bool | None = None
    student_friendly: bool | None = None
    guarantor_required: bool | None = None
    virtual_viewing: bool | None = None
    registration_allowed: bool | None = None

    contact_name: str | None = None
    contact_method: str | None = None
    image_urls: list[str] = Field(default_factory=list)

    published_at: dt.datetime | None = None

    @field_validator("canonical_url")
    @classmethod
    def _must_be_https(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError(f"canonical_url must be https, got {v!r}")
        return v

    @field_validator("monthly_base_rent_chf", "monthly_additional_costs_chf", "total_monthly_cost_chf",
                     "deposit_chf")
    @classmethod
    def _sane_money(cls, v: float | None) -> float | None:
        # Guards against parser drift producing absurd values.
        if v is not None and (v < 0 or v > 100_000):
            return None
        return v

    @field_validator("room_count")
    @classmethod
    def _sane_rooms(cls, v: float | None) -> float | None:
        if v is not None and (v <= 0 or v > 30):
            return None
        return v

    @field_validator("latitude")
    @classmethod
    def _sane_lat(cls, v: float | None) -> float | None:
        return v if v is None or -90 <= v <= 90 else None

    @field_validator("longitude")
    @classmethod
    def _sane_lon(cls, v: float | None) -> float | None:
        return v if v is None or -180 <= v <= 180 else None

    def effective_total_cost(self) -> float | None:
        """Total monthly cost, derived from base + charges when not given."""
        if self.total_monthly_cost_chf is not None:
            return self.total_monthly_cost_chf
        if self.monthly_base_rent_chf is None:
            return None
        return self.monthly_base_rent_chf + (self.monthly_additional_costs_chf or 0.0)

    def compute_content_hash(self) -> str:
        """Hash of the fields whose change is materially interesting."""
        parts = [
            self.title.strip(),
            f"{self.effective_total_cost()}",
            f"{self.monthly_base_rent_chf}",
            f"{self.room_count}",
            f"{self.available_from}",
            f"{self.available_until}",
            f"{self.furnished}",
            (self.address or "").strip().lower(),
        ]
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()

    def dedup_fingerprint(self) -> str:
        """Cross-provider identity of the underlying property.

        Deliberately coarse: street+postcode+rooms+rounded rent. Listings that
        agree on all four are almost certainly the same flat.
        """
        street = re.sub(r"[^a-z0-9]+", "", (self.address or "").lower())
        cost = self.effective_total_cost()
        rent_bucket = int(round(cost / 50.0)) if cost else -1
        rooms = self.room_count if self.room_count is not None else -1
        basis = f"{street}|{(self.postal_code or '').strip()}|{rooms}|{rent_bucket}"
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]


@runtime_checkable
class HousingProvider(Protocol):
    """Contract every provider adapter implements."""

    name: str

    async def search(self, filters: SearchFilters) -> list[RawListing]: ...

    async def get_listing_details(self, external_id: str) -> RawListing | None: ...


class BaseProvider:
    """Shared plumbing: config access and request accounting."""

    name: str = "base"
    # Hosts this provider is permitted to contact (SSRF allowlist).
    allowed_hosts: set[str] = set()

    def __init__(self, app_config: AppConfig, provider_config: ProviderConfig) -> None:
        self.app_config = app_config
        self.config = provider_config
        self.requests_made = 0

    async def search(self, filters: SearchFilters) -> list[RawListing]:  # pragma: no cover - interface
        raise NotImplementedError

    async def get_listing_details(self, external_id: str) -> RawListing | None:  # pragma: no cover
        return None

    async def aclose(self) -> None:
        return None
