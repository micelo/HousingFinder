"""Notification dispatch, duplicate suppression and Telegram failure handling."""

from __future__ import annotations

import datetime as dt

import httpx
import pytest
import respx

from app.database import session_scope
from app.models.listing import Listing
from app.models.notification import NotificationStatus, NotificationType
from app.repositories.notification_repository import NotificationRepository
from app.services.notification_service import NotificationService
from app.telegram.client import TelegramClient

API = "https://api.telegram.org/bot123:TEST"


def make_row(**overrides) -> Listing:
    base = {
        "provider": "flatfox",
        "provider_listing_id": "1001",
        "canonical_url": "https://flatfox.ch/en/flat/studio/1001/",
        "title": "Studio in Ecublens",
        "total_monthly_cost_chf": 1100.0,
        "property_type": "studio",
        "room_count": 1.0,
        "city": "Ecublens",
        "available_from": dt.date(2026, 9, 1),
        "match_score": 88,
        "matched": True,
        "content_hash": "hash-v1",
    }
    base.update(overrides)
    return Listing(**base)


@pytest.fixture
def client() -> TelegramClient:
    return TelegramClient("123:TEST", client=httpx.AsyncClient(base_url=API, timeout=5))


@respx.mock
async def test_sends_new_listing_and_records_it(db, app_config, secrets, client):
    route = respx.post(f"{API}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})
    )
    async with session_scope() as session:
        session.add(make_row())
        await session.flush()

    async with session_scope() as session:
        listing = await session.get(Listing, 1)
        repo = NotificationRepository(session)
        service = NotificationService(client, repo, app_config, secrets)
        sent = await service.notify_listing(listing, NotificationType.NEW_LISTING)

    assert sent is True
    assert route.called
    async with session_scope() as session:
        assert await NotificationRepository(session).already_sent(1, NotificationType.NEW_LISTING, "hash-v1")


@respx.mock
async def test_same_listing_is_never_notified_twice(db, app_config, secrets, client):
    route = respx.post(f"{API}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
    )
    async with session_scope() as session:
        session.add(make_row())
        await session.flush()

    for _ in range(3):
        async with session_scope() as session:
            listing = await session.get(Listing, 1)
            service = NotificationService(
                client, NotificationRepository(session), app_config, secrets
            )
            await service.notify_listing(listing, NotificationType.NEW_LISTING)

    assert route.call_count == 1


@respx.mock
async def test_changed_content_hash_allows_a_new_notification(db, app_config, secrets, client):
    route = respx.post(f"{API}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
    )
    async with session_scope() as session:
        session.add(make_row())
        await session.flush()

    async with session_scope() as session:
        listing = await session.get(Listing, 1)
        service = NotificationService(client, NotificationRepository(session), app_config, secrets)
        await service.notify_listing(listing, NotificationType.NEW_LISTING)

    # Rent dropped: new content hash, different notification type.
    async with session_scope() as session:
        listing = await session.get(Listing, 1)
        listing.content_hash = "hash-v2"
        listing.total_monthly_cost_chf = 950.0
        service = NotificationService(client, NotificationRepository(session), app_config, secrets)
        sent = await service.notify_listing(listing, NotificationType.PRICE_DROP)

    assert sent is True
    assert route.call_count == 2


@respx.mock
async def test_ignored_listing_is_never_notified(db, app_config, secrets, client):
    route = respx.post(f"{API}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
    )
    async with session_scope() as session:
        session.add(make_row(ignored=True))
        await session.flush()

    async with session_scope() as session:
        listing = await session.get(Listing, 1)
        service = NotificationService(client, NotificationRepository(session), app_config, secrets)
        assert await service.notify_listing(listing) is False
    assert not route.called


@respx.mock
async def test_telegram_failure_is_recorded_and_not_marked_sent(db, app_config, secrets, client):
    """A failed send must be retryable next cycle, not silently suppressed."""
    respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(500))
    async with session_scope() as session:
        session.add(make_row())
        await session.flush()

    async with session_scope() as session:
        listing = await session.get(Listing, 1)
        service = NotificationService(client, NotificationRepository(session), app_config, secrets)
        sent = await service.notify_listing(listing)

    assert sent is False
    async with session_scope() as session:
        repo = NotificationRepository(session)
        # Not recorded as SENT, so a later cycle may try again.
        assert await repo.already_sent(1, NotificationType.NEW_LISTING, "hash-v1") is False


@respx.mock
async def test_falls_back_to_text_when_photo_is_rejected(db, app_config, secrets, client):
    photo = respx.post(f"{API}/sendPhoto").mock(
        return_value=httpx.Response(200, json={"ok": False, "description": "wrong file identifier"})
    )
    message = respx.post(f"{API}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 5}})
    )
    async with session_scope() as session:
        session.add(make_row(image_urls="https://flatfox.ch/media/a.jpg"))
        await session.flush()

    async with session_scope() as session:
        listing = await session.get(Listing, 1)
        service = NotificationService(client, NotificationRepository(session), app_config, secrets)
        assert await service.notify_listing(listing) is True

    assert photo.called
    assert message.called


@respx.mock
async def test_admin_alerts_are_rate_limited(db, app_config, secrets, client):
    route = respx.post(f"{API}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
    )
    for _ in range(4):
        async with session_scope() as session:
            service = NotificationService(client, NotificationRepository(session), app_config, secrets)
            await service.send_admin_alert("provider_failure:flatfox", "Provider failing", "boom")

    # Cooldown means only the first one goes out.
    assert route.call_count == 1


@respx.mock
async def test_notification_status_failed_is_persisted(db, app_config, secrets, client):
    respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(400, json={"ok": False}))
    async with session_scope() as session:
        session.add(make_row())
        await session.flush()

    async with session_scope() as session:
        listing = await session.get(Listing, 1)
        service = NotificationService(client, NotificationRepository(session), app_config, secrets)
        await service.notify_listing(listing)

    async with session_scope() as session:
        from sqlalchemy import select

        from app.models.notification import Notification

        rows = list(await session.scalars(select(Notification)))
        assert len(rows) == 1
        assert rows[0].status == NotificationStatus.FAILED
        assert rows[0].error_message
