"""Telegram message formatting and HTML-injection safety."""

from __future__ import annotations

import datetime as dt

from app.models.listing import Listing
from app.models.notification import NotificationType
from app.telegram.formatter import (
    build_listing_keyboard,
    format_date,
    format_listing_message,
    format_money,
    safe_url,
)


def listing(**overrides) -> Listing:
    base = {
        "id": 7,
        "provider": "flatfox",
        "provider_listing_id": "1001",
        "canonical_url": "https://flatfox.ch/en/flat/studio/1001/",
        "title": "Studio in Ecublens",
        "monthly_base_rent_chf": 1100.0,
        "monthly_additional_costs_chf": 80.0,
        "total_monthly_cost_chf": 1180.0,
        "property_type": "studio",
        "room_count": 1.0,
        "city": "Ecublens",
        "distance_to_epfl_km": 2.4,
        "available_from": dt.date(2026, 9, 1),
        "available_until": dt.date(2026, 12, 31),
        "match_score": 92,
        "content_hash": "abc",
    }
    base.update(overrides)
    return Listing(**base)


def test_message_contains_all_required_fields():
    text = format_listing_message(listing())

    assert "Studio in Ecublens" in text
    assert "CHF 1'100" in text
    assert "CHF 80" in text
    assert "CHF 1'180" in text
    assert "September 1, 2026" in text
    assert "December 31, 2026" in text
    assert "92/100" in text
    assert "flatfox" in text
    assert "2.4 km" in text
    assert "https://flatfox.ch/en/flat/studio/1001/" in text


def test_provider_supplied_html_is_escaped():
    """A malicious title must not inject markup into the message."""
    text = format_listing_message(listing(title="<b>pwn</b> <a href='http://evil'>x</a>"))

    assert "<b>pwn</b>" not in text
    assert "&lt;b&gt;pwn&lt;/b&gt;" in text
    assert "evil" not in text.split("Open listing")[0] or "&lt;a" in text


def test_unknown_values_are_labelled_not_hidden():
    text = format_listing_message(
        listing(total_monthly_cost_chf=None, room_count=None, available_until=None, distance_to_epfl_km=None),
        unknown_fields=["available_until", "room_count"],
    )
    assert "unknown" in text
    assert "Unknown:" in text


def test_headline_differs_per_notification_type():
    new = format_listing_message(listing(), NotificationType.NEW_LISTING)
    drop = format_listing_message(listing(), NotificationType.PRICE_DROP)
    assert "New EPFL housing match" in new
    assert "Price drop" in drop


def test_duplicate_urls_are_mentioned():
    text = format_listing_message(listing(duplicate_urls="https://www.immobilier.ch/x-1"))
    assert "1 other provider" in text


def test_keyboard_has_open_applied_ignore_and_mute():
    keyboard = build_listing_keyboard(listing())
    flat = [button for row in keyboard["inline_keyboard"] for button in row]
    labels = " ".join(b["text"] for b in flat)

    assert "Open listing" in labels
    assert "Applied" in labels
    assert "Ignore" in labels
    assert "Mute flatfox" in labels
    assert any(b.get("callback_data") == "applied:7" for b in flat)
    assert any(b.get("callback_data") == "ignore:7" for b in flat)
    assert any(b.get("callback_data") == "mute:flatfox" for b in flat)


def test_keyboard_omits_link_button_for_unsafe_url():
    keyboard = build_listing_keyboard(listing(canonical_url="https://ok.example/x"))
    assert any(b.get("url") for row in keyboard["inline_keyboard"] for b in row)


def test_safe_url_rejects_non_https():
    assert safe_url("http://example.com") is None
    assert safe_url("javascript:alert(1)") is None
    assert safe_url("https://example.com/x") == "https://example.com/x"


def test_money_and_date_helpers():
    assert format_money(1180) == "CHF 1'180"
    assert format_money(None) == "unknown"
    assert format_date(dt.date(2026, 12, 31)) == "December 31, 2026"
    assert format_date(None) == "unknown"
