"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-07-21
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "listings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("provider_listing_id", sa.String(length=128), nullable=False),
        sa.Column("canonical_url", sa.Text(), nullable=False),
        sa.Column("duplicate_urls", sa.Text(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("monthly_base_rent_chf", sa.Float(), nullable=True),
        sa.Column("monthly_additional_costs_chf", sa.Float(), nullable=True),
        sa.Column("total_monthly_cost_chf", sa.Float(), nullable=True),
        sa.Column("deposit_chf", sa.Float(), nullable=True),
        sa.Column("property_type", sa.String(length=48), nullable=True),
        sa.Column("room_count", sa.Float(), nullable=True),
        sa.Column("shared_accommodation", sa.Boolean(), nullable=True),
        sa.Column("private_room", sa.Boolean(), nullable=True),
        sa.Column("furnished", sa.Boolean(), nullable=True),
        sa.Column("available_from", sa.Date(), nullable=True),
        sa.Column("available_until", sa.Date(), nullable=True),
        sa.Column("minimum_rental_months", sa.Integer(), nullable=True),
        sa.Column("maximum_rental_months", sa.Integer(), nullable=True),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("postal_code", sa.String(length=16), nullable=True),
        sa.Column("city", sa.String(length=128), nullable=True),
        sa.Column("latitude", sa.Float(), nullable=True),
        sa.Column("longitude", sa.Float(), nullable=True),
        sa.Column("distance_to_epfl_km", sa.Float(), nullable=True),
        sa.Column("estimated_public_transport_minutes", sa.Integer(), nullable=True),
        sa.Column("utilities_included", sa.Boolean(), nullable=True),
        sa.Column("student_friendly", sa.Boolean(), nullable=True),
        sa.Column("guarantor_required", sa.Boolean(), nullable=True),
        sa.Column("virtual_viewing", sa.Boolean(), nullable=True),
        sa.Column("registration_allowed", sa.Boolean(), nullable=True),
        sa.Column("contact_name", sa.Text(), nullable=True),
        sa.Column("contact_method", sa.Text(), nullable=True),
        sa.Column("image_urls", sa.Text(), nullable=True),
        sa.Column("match_score", sa.Integer(), nullable=True),
        sa.Column("matched", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("dedup_group", sa.String(length=64), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("ignored", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("applied", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "provider_listing_id", name="uq_listing_provider_external_id"),
    )
    op.create_index("ix_listings_dedup_group", "listings", ["dedup_group"])
    op.create_index("ix_listings_status_last_seen", "listings", ["status", "last_seen_at"])
    op.create_index("ix_listings_provider_seen", "listings", ["provider", "first_seen_at"])

    op.create_table(
        "notifications",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("listing_id", sa.Integer(), nullable=True),
        sa.Column("notification_type", sa.String(length=32), nullable=False),
        sa.Column("telegram_chat_id", sa.String(length=64), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("telegram_message_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="sent"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_notifications_listing_id", "notifications", ["listing_id"])
    op.create_index("ix_notifications_sent_at", "notifications", ["sent_at"])
    op.create_index(
        "uq_notification_listing_type_hash",
        "notifications",
        ["listing_id", "notification_type", "content_hash"],
        unique=True,
    )

    op.create_table(
        "provider_health",
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("average_response_time_ms", sa.Float(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("auto_disabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("provider"),
    )

    op.create_table(
        "scheduler_locks",
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("holder", sa.String(length=128), nullable=True),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.PrimaryKeyConstraint("name"),
    )

    op.create_table(
        "search_cycles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("cycle_id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("requests_made", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("listings_found", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("new_listings", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_listings", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("matching_listings", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("notifications_sent", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("errors", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_search_cycles_cycle_id", "search_cycles", ["cycle_id"])

    op.create_table(
        "geo_cache",
        sa.Column("key", sa.String(length=255), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=True),
        sa.Column("longitude", sa.Float(), nullable=True),
        sa.Column("minutes", sa.Integer(), nullable=True),
        sa.Column("resolved", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )

    op.create_table(
        "admin_alerts",
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )

    op.create_table(
        "app_state",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )


def downgrade() -> None:
    op.drop_table("app_state")
    op.drop_table("admin_alerts")
    op.drop_table("geo_cache")
    op.drop_index("ix_search_cycles_cycle_id", table_name="search_cycles")
    op.drop_table("search_cycles")
    op.drop_table("scheduler_locks")
    op.drop_table("provider_health")
    op.drop_index("uq_notification_listing_type_hash", table_name="notifications")
    op.drop_index("ix_notifications_sent_at", table_name="notifications")
    op.drop_index("ix_notifications_listing_id", table_name="notifications")
    op.drop_table("notifications")
    op.drop_index("ix_listings_provider_seen", table_name="listings")
    op.drop_index("ix_listings_status_last_seen", table_name="listings")
    op.drop_index("ix_listings_dedup_group", table_name="listings")
    op.drop_table("listings")
