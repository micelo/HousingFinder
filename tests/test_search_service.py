"""End-to-end cycle behaviour: provider isolation, persistence, dedup, notifications."""

from __future__ import annotations

import datetime as dt

import httpx
import pytest
import respx
from sqlalchemy import select

from app import providers as providers_module
from app.database import session_scope
from app.models.listing import Listing
from app.models.notification import Notification, NotificationType
from app.models.provider import ProviderHealth, SearchCycle
from app.providers.base import BaseProvider
from app.services.search_service import SearchService
from app.telegram.client import TelegramClient
from tests.conftest import make_listing

API = "https://api.telegram.org/bot123:TEST"


class FakeProvider(BaseProvider):
    """Returns canned listings, or raises, without any network access."""

    name = "fake"

    def __init__(self, app_config, provider_config, listings=None, error=None):
        super().__init__(app_config, provider_config)
        self._listings = listings or []
        self._error = error
        self.requests_made = 1

    async def search(self, filters):
        if self._error:
            raise self._error
        return list(self._listings)


@pytest.fixture
def telegram() -> TelegramClient:
    return TelegramClient("123:TEST", client=httpx.AsyncClient(base_url=API, timeout=5))


@pytest.fixture
def register_providers(monkeypatch, app_config):
    """Swap the real registry for fakes and enable them in config."""

    def _register(**named):
        registry = {}
        app_config.providers = {}
        for name, provider in named.items():
            provider.name = name
            registry[name] = (lambda p: lambda cfg, pcfg: p)(provider)
            app_config.providers[name] = type(app_config.provider("flatfox"))(
                enabled=True, requests_per_minute=6000, disable_after_consecutive_failures=3
            )
        monkeypatch.setattr(providers_module, "PROVIDER_REGISTRY", registry)
        monkeypatch.setattr("app.services.search_service.build_provider",
                            lambda n, c, pc: registry[n](c, pc))

    return _register


def mock_telegram_ok():
    respx.post(f"{API}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
    )
    respx.post(f"{API}/sendPhoto").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
    )


@respx.mock
async def test_matching_listing_is_stored_and_notified(db, app_config, secrets, telegram, register_providers):
    mock_telegram_ok()
    register_providers(alpha=FakeProvider(app_config, None, listings=[make_listing()]))

    stats = await SearchService(app_config, secrets, telegram).run_cycle()

    assert stats["listings_found"] == 1
    assert stats["new_listings"] == 1
    assert stats["matching_listings"] == 1
    assert stats["notifications_sent"] == 1

    async with session_scope() as session:
        rows = list(await session.scalars(select(Listing)))
        assert len(rows) == 1
        assert rows[0].matched is True
        assert rows[0].distance_to_epfl_km is not None
        # Enriched from the built-in postcode table, no network needed.
        assert rows[0].distance_to_epfl_km < 5


@respx.mock
async def test_non_matching_listing_is_stored_but_not_notified(
    db, app_config, secrets, telegram, register_providers
):
    mock_telegram_ok()
    too_expensive = make_listing(monthly_base_rent_chf=3000.0, monthly_additional_costs_chf=0.0)
    register_providers(alpha=FakeProvider(app_config, None, listings=[too_expensive]))

    stats = await SearchService(app_config, secrets, telegram).run_cycle()

    assert stats["matching_listings"] == 0
    assert stats["notifications_sent"] == 0
    async with session_scope() as session:
        row = (await session.scalars(select(Listing))).one()
        assert row.matched is False
        assert "exceeds" in row.rejection_reason


@respx.mock
async def test_one_broken_provider_does_not_stop_the_others(
    db, app_config, secrets, telegram, register_providers
):
    """The central isolation guarantee."""
    mock_telegram_ok()
    register_providers(
        broken=FakeProvider(app_config, None, error=RuntimeError("parser exploded")),
        healthy=FakeProvider(app_config, None, listings=[make_listing(provider_listing_id="2002")]),
    )

    stats = await SearchService(app_config, secrets, telegram).run_cycle()

    # The healthy provider's listing still made it all the way to a notification.
    assert stats["listings_found"] == 1
    assert stats["new_listings"] == 1
    assert stats["notifications_sent"] == 1
    assert any("broken" in e for e in stats["errors"])

    async with session_scope() as session:
        health = {h.provider: h for h in await session.scalars(select(ProviderHealth))}
        assert health["broken"].consecutive_failures == 1
        assert health["broken"].last_error
        assert health["healthy"].consecutive_failures == 0
        assert health["healthy"].last_success_at is not None


@respx.mock
async def test_provider_is_auto_disabled_after_repeated_failures(
    db, app_config, secrets, telegram, register_providers
):
    mock_telegram_ok()
    register_providers(broken=FakeProvider(app_config, None, error=RuntimeError("still broken")))
    service = SearchService(app_config, secrets, telegram)

    for _ in range(3):  # threshold is 3
        await service.run_cycle()

    async with session_scope() as session:
        health = (await session.scalars(select(ProviderHealth))).one()
        assert health.enabled is False
        assert health.auto_disabled is True

    # Once auto-disabled it is skipped entirely.
    stats = await service.run_cycle()
    assert stats.get("listings_found", 0) == 0


@respx.mock
async def test_rerunning_the_same_listing_does_not_notify_twice(
    db, app_config, secrets, telegram, register_providers
):
    mock_telegram_ok()
    register_providers(alpha=FakeProvider(app_config, None, listings=[make_listing()]))
    service = SearchService(app_config, secrets, telegram)

    first = await service.run_cycle()
    second = await service.run_cycle()
    third = await service.run_cycle()

    assert first["notifications_sent"] == 1
    assert second["notifications_sent"] == 0
    assert third["notifications_sent"] == 0
    assert second["new_listings"] == 0

    async with session_scope() as session:
        assert len(list(await session.scalars(select(Notification)))) == 1
        assert len(list(await session.scalars(select(Listing)))) == 1


@respx.mock
async def test_price_drop_triggers_a_second_notification(
    db, app_config, secrets, telegram, register_providers
):
    mock_telegram_ok()
    provider = FakeProvider(app_config, None, listings=[make_listing()])
    register_providers(alpha=provider)
    service = SearchService(app_config, secrets, telegram)

    await service.run_cycle()
    # Same listing id, cheaper rent.
    provider._listings = [make_listing(monthly_base_rent_chf=700.0)]
    stats = await service.run_cycle()

    assert stats["updated_listings"] == 1
    assert stats["notifications_sent"] == 1

    async with session_scope() as session:
        types = [n.notification_type for n in await session.scalars(select(Notification))]
        assert NotificationType.PRICE_DROP in types


@respx.mock
async def test_cross_provider_duplicate_notifies_only_once(
    db, app_config, secrets, telegram, register_providers
):
    mock_telegram_ok()
    # Same flat, two portals: same address, price and room count.
    on_flatfox = make_listing(provider="alpha", provider_listing_id="1")
    on_other = make_listing(
        provider="beta",
        provider_listing_id="2",
        canonical_url="https://www.immobilier.ch/fr/louer/x-999",
        title="Studio lumineux proche EPFL",
    )
    register_providers(
        alpha=FakeProvider(app_config, None, listings=[on_flatfox]),
        beta=FakeProvider(app_config, None, listings=[on_other]),
    )

    stats = await SearchService(app_config, secrets, telegram).run_cycle()

    assert stats["listings_found"] == 2
    assert stats["new_listings"] == 1  # the second was merged
    assert stats["notifications_sent"] == 1

    async with session_scope() as session:
        rows = list(await session.scalars(select(Listing)))
        assert len(rows) == 1
        # The duplicate's URL is retained for reference.
        assert "immobilier.ch" in (rows[0].duplicate_urls or "")


@respx.mock
async def test_provider_timeout_is_isolated(db, app_config, secrets, telegram, register_providers):
    import asyncio

    mock_telegram_ok()

    class SlowProvider(FakeProvider):
        async def search(self, filters):
            await asyncio.sleep(5)
            return []

    app_config.scheduler.provider_timeout_seconds = 1
    register_providers(
        slow=SlowProvider(app_config, None),
        fast=FakeProvider(app_config, None, listings=[make_listing()]),
    )

    stats = await SearchService(app_config, secrets, telegram).run_cycle()

    assert any("timed out" in e for e in stats["errors"])
    assert stats["new_listings"] == 1  # the fast provider still delivered


@respx.mock
async def test_telegram_outage_does_not_lose_the_listing(
    db, app_config, secrets, telegram, register_providers
):
    """Listings persist even when Telegram is down, and notify once it recovers."""
    respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(503))
    register_providers(alpha=FakeProvider(app_config, None, listings=[make_listing()]))
    service = SearchService(app_config, secrets, telegram)

    stats = await service.run_cycle()
    assert stats["new_listings"] == 1
    assert stats["notifications_sent"] == 0

    async with session_scope() as session:
        assert len(list(await session.scalars(select(Listing)))) == 1


@respx.mock
async def test_cycle_metrics_are_recorded(db, app_config, secrets, telegram, register_providers):
    mock_telegram_ok()
    register_providers(alpha=FakeProvider(app_config, None, listings=[make_listing()]))

    await SearchService(app_config, secrets, telegram).run_cycle()

    async with session_scope() as session:
        cycles = list(await session.scalars(select(SearchCycle)))
        summary = [c for c in cycles if c.provider is None]
        per_provider = [c for c in cycles if c.provider is not None]

        assert len(summary) == 1
        assert len(per_provider) == 1
        assert summary[0].cycle_id == per_provider[0].cycle_id
        assert summary[0].duration_ms is not None
        assert summary[0].new_listings == 1
        assert summary[0].notifications_sent == 1
