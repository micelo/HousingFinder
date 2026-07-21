"""Telegram message formatting.

Uses Telegram HTML parse mode. Every value interpolated into a message is
escaped, and URLs are validated, so provider-controlled text can never
inject markup into the message.
"""

from __future__ import annotations

import datetime as dt
from html import escape
from typing import Any
from urllib.parse import urlsplit

from app.models.listing import Listing
from app.models.notification import NotificationType

_MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]

_TYPE_LABELS = {
    "studio": "Studio",
    "apartment": "Apartment",
    "room_in_shared_flat": "Private room in shared flat",
    "shared_accommodation": "Shared accommodation",
    "house": "House",
    "other": "Other",
}

_HEADLINES = {
    NotificationType.NEW_LISTING: "🏠 New EPFL housing match",
    NotificationType.PRICE_DROP: "📉 Price drop on a match",
    NotificationType.AVAILABILITY_CHANGED: "📅 Availability changed",
    NotificationType.BECAME_AVAILABLE: "✅ Listing became available",
    NotificationType.SCORE_IMPROVED: "⭐ Match improved",
}


def esc(value: Any) -> str:
    return escape(str(value), quote=False)


def safe_url(url: str) -> str | None:
    """Only allow plain https URLs into messages and buttons."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname:
        return None
    return url


def format_money(value: float | None) -> str:
    if value is None:
        return "unknown"
    return f"CHF {value:,.0f}".replace(",", "'")


def format_date(value: dt.date | None) -> str:
    if value is None:
        return "unknown"
    return f"{_MONTHS[value.month - 1]} {value.day}, {value.year}"


def format_listing_message(
    listing: Listing,
    notification_type: str = NotificationType.NEW_LISTING,
    unknown_fields: list[str] | None = None,
) -> str:
    """Build the notification body for one listing."""
    lines: list[str] = [f"<b>{esc(_HEADLINES.get(notification_type, 'Housing match'))}</b>", ""]

    lines.append(f"<b>Title:</b> {esc(listing.title)}")

    if listing.monthly_base_rent_chf is not None:
        lines.append(f"<b>Rent:</b> {esc(format_money(listing.monthly_base_rent_chf))}/month")
    if listing.monthly_additional_costs_chf:
        lines.append(f"<b>Additional costs:</b> {esc(format_money(listing.monthly_additional_costs_chf))}")
    lines.append(f"<b>Total:</b> {esc(format_money(listing.total_monthly_cost_chf))}/month")

    rooms = f"{listing.room_count:g}" if listing.room_count is not None else "unknown"
    lines.append(f"<b>Rooms:</b> {esc(rooms)}")
    lines.append(f"<b>Type:</b> {esc(_TYPE_LABELS.get(listing.property_type or '', 'unknown'))}")

    location = listing.city or listing.postal_code or "unknown"
    lines.append(f"<b>Location:</b> {esc(location)}")

    distance = (
        f"{listing.distance_to_epfl_km:.1f} km" if listing.distance_to_epfl_km is not None else "unknown"
    )
    lines.append(f"<b>Distance to EPFL:</b> {esc(distance)}")

    if listing.estimated_public_transport_minutes is not None:
        lines.append(f"<b>Commute (est.):</b> {esc(listing.estimated_public_transport_minutes)} min")

    lines.append(f"<b>Available from:</b> {esc(format_date(listing.available_from))}")
    lines.append(f"<b>Available until:</b> {esc(format_date(listing.available_until))}")

    if listing.furnished is not None:
        lines.append(f"<b>Furnished:</b> {'yes' if listing.furnished else 'no'}")
    if listing.utilities_included is not None:
        lines.append(f"<b>Utilities included:</b> {'yes' if listing.utilities_included else 'no'}")

    lines.append(f"<b>Match score:</b> {esc(listing.match_score if listing.match_score is not None else '?')}/100")
    lines.append(f"<b>Provider:</b> {esc(listing.provider)}")

    if unknown_fields:
        lines.append(f"<i>Unknown: {esc(', '.join(sorted(set(unknown_fields))))}</i>")

    url = safe_url(listing.canonical_url)
    if url:
        lines += ["", f'<a href="{esc(url)}">Open listing</a>']

    extra = [u for u in (listing.duplicate_urls or "").split("\n") if safe_url(u.strip())]
    if extra:
        lines.append(f"<i>Also listed on {len(extra)} other provider(s)</i>")

    return "\n".join(lines)


def build_listing_keyboard(listing: Listing) -> dict[str, Any] | None:
    """Inline buttons: open / applied / ignore / mute provider."""
    url = safe_url(listing.canonical_url)
    first_row: list[dict[str, Any]] = []
    if url:
        first_row.append({"text": "🔗 Open listing", "url": url})

    rows: list[list[dict[str, Any]]] = []
    if first_row:
        rows.append(first_row)
    rows.append(
        [
            {"text": "✅ Applied", "callback_data": f"applied:{listing.id}"},
            {"text": "🚫 Ignore", "callback_data": f"ignore:{listing.id}"},
        ]
    )
    rows.append([{"text": f"🔕 Mute {listing.provider}", "callback_data": f"mute:{listing.provider}"}])
    return {"inline_keyboard": rows} if rows else None


def format_admin_alert(title: str, detail: str) -> str:
    return f"<b>⚠️ {esc(title)}</b>\n\n{esc(detail)}"
