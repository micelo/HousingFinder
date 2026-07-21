from __future__ import annotations

import datetime as dt
from enum import StrEnum

from sqlalchemy import Boolean, Date, DateTime, Float, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class ListingStatus(StrEnum):
    ACTIVE = "active"
    INACTIVE = "inactive"
    EXPIRED = "expired"


class Listing(Base):
    """A normalized listing from any provider.

    `content_hash` covers the user-visible fields and drives change detection;
    `dedup_group` links the same physical property across providers.
    """

    __tablename__ = "listings"
    __table_args__ = (
        UniqueConstraint("provider", "provider_listing_id", name="uq_listing_provider_external_id"),
        Index("ix_listings_dedup_group", "dedup_group"),
        Index("ix_listings_status_last_seen", "status", "last_seen_at"),
        Index("ix_listings_provider_seen", "provider", "first_seen_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_listing_id: Mapped[str] = mapped_column(String(128), nullable=False)
    canonical_url: Mapped[str] = mapped_column(Text, nullable=False)
    # Other providers' URLs for the same property, newline-separated.
    duplicate_urls: Mapped[str | None] = mapped_column(Text)

    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)

    monthly_base_rent_chf: Mapped[float | None] = mapped_column(Float)
    monthly_additional_costs_chf: Mapped[float | None] = mapped_column(Float)
    total_monthly_cost_chf: Mapped[float | None] = mapped_column(Float)
    deposit_chf: Mapped[float | None] = mapped_column(Float)

    property_type: Mapped[str | None] = mapped_column(String(48))
    room_count: Mapped[float | None] = mapped_column(Float)
    shared_accommodation: Mapped[bool | None] = mapped_column(Boolean)
    private_room: Mapped[bool | None] = mapped_column(Boolean)
    furnished: Mapped[bool | None] = mapped_column(Boolean)

    available_from: Mapped[dt.date | None] = mapped_column(Date)
    available_until: Mapped[dt.date | None] = mapped_column(Date)
    minimum_rental_months: Mapped[int | None] = mapped_column(Integer)
    maximum_rental_months: Mapped[int | None] = mapped_column(Integer)

    address: Mapped[str | None] = mapped_column(Text)
    postal_code: Mapped[str | None] = mapped_column(String(16))
    city: Mapped[str | None] = mapped_column(String(128))
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    distance_to_epfl_km: Mapped[float | None] = mapped_column(Float)
    estimated_public_transport_minutes: Mapped[int | None] = mapped_column(Integer)

    utilities_included: Mapped[bool | None] = mapped_column(Boolean)
    student_friendly: Mapped[bool | None] = mapped_column(Boolean)
    guarantor_required: Mapped[bool | None] = mapped_column(Boolean)
    virtual_viewing: Mapped[bool | None] = mapped_column(Boolean)
    registration_allowed: Mapped[bool | None] = mapped_column(Boolean)

    contact_name: Mapped[str | None] = mapped_column(Text)
    contact_method: Mapped[str | None] = mapped_column(Text)
    image_urls: Mapped[str | None] = mapped_column(Text)  # newline-separated

    match_score: Mapped[int | None] = mapped_column(Integer)
    matched: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Why a listing was rejected, for debugging the filters.
    rejection_reason: Mapped[str | None] = mapped_column(Text)

    dedup_group: Mapped[str | None] = mapped_column(String(64))
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    status: Mapped[str] = mapped_column(String(16), default=ListingStatus.ACTIVE, nullable=False)
    # User actions from Telegram inline buttons.
    ignored: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    applied: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    first_seen_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_changed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    last_checked_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    def image_list(self) -> list[str]:
        return [u for u in (self.image_urls or "").split("\n") if u.strip()]
