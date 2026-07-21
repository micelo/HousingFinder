"""Scheduler locking, pause state and repository behaviour."""

from __future__ import annotations

import datetime as dt

import httpx
import pytest
from sqlalchemy import select

from app.database import session_scope
from app.models.base import utcnow
from app.models.listing import Listing
from app.models.provider import SchedulerLock
from app.repositories.listing_repository import ListingRepository
from app.repositories.provider_repository import (
    CycleRepository,
    LockRepository,
    ProviderRepository,
    StateRepository,
)
from app.scheduler import CYCLE_LOCK, MonitorScheduler
from app.services.search_service import SearchService
from app.telegram.client import TelegramClient
from app.telegram.commands import PAUSED_KEY

API = "https://api.telegram.org/bot123:TEST"


@pytest.fixture
def telegram() -> TelegramClient:
    return TelegramClient("123:TEST", client=httpx.AsyncClient(base_url=API, timeout=5))


# ---- locking ----------------------------------------------------------


async def test_second_holder_cannot_take_a_fresh_lock(db):
    async with session_scope() as session:
        assert await LockRepository(session).acquire(CYCLE_LOCK, "host-a", 30) is True
    async with session_scope() as session:
        assert await LockRepository(session).acquire(CYCLE_LOCK, "host-b", 30) is False


async def test_lock_is_reusable_after_release(db):
    async with session_scope() as session:
        await LockRepository(session).acquire(CYCLE_LOCK, "host-a", 30)
    async with session_scope() as session:
        await LockRepository(session).release(CYCLE_LOCK, "host-a")
    async with session_scope() as session:
        assert await LockRepository(session).acquire(CYCLE_LOCK, "host-b", 30) is True


async def test_stale_lock_is_stolen_from_a_dead_holder(db):
    async with session_scope() as session:
        await LockRepository(session).acquire(CYCLE_LOCK, "dead-host", 30)

    # Simulate the holder dying an hour ago without releasing.
    async with session_scope() as session:
        lock = await session.get(SchedulerLock, CYCLE_LOCK)
        lock.heartbeat_at = utcnow() - dt.timedelta(hours=1)
        lock.acquired_at = utcnow() - dt.timedelta(hours=1)

    async with session_scope() as session:
        assert await LockRepository(session).acquire(CYCLE_LOCK, "live-host", 30) is True


async def test_release_by_a_different_holder_is_ignored(db):
    async with session_scope() as session:
        await LockRepository(session).acquire(CYCLE_LOCK, "host-a", 30)
    async with session_scope() as session:
        await LockRepository(session).release(CYCLE_LOCK, "host-b")
    async with session_scope() as session:
        # Still held by host-a.
        assert await LockRepository(session).acquire(CYCLE_LOCK, "host-c", 30) is False


async def test_scheduler_skips_cycle_when_paused(db, app_config, secrets, telegram):
    async with session_scope() as session:
        await StateRepository(session).set_bool(PAUSED_KEY, True)

    scheduler = MonitorScheduler(app_config, secrets, SearchService(app_config, secrets, telegram))
    assert await scheduler.run_cycle_locked() == {}


async def test_scheduler_releases_lock_even_when_cycle_raises(db, app_config, secrets, telegram):
    class Exploding(SearchService):
        async def run_cycle(self):
            raise RuntimeError("boom")

    scheduler = MonitorScheduler(app_config, secrets, Exploding(app_config, secrets, telegram))
    assert await scheduler.run_cycle_locked() == {}

    # The lock must not be left dangling after a crash.
    async with session_scope() as session:
        lock = await session.get(SchedulerLock, CYCLE_LOCK)
        assert lock.locked is False


# ---- repositories -----------------------------------------------------


def _listing(**overrides) -> Listing:
    base = {
        "provider": "flatfox",
        "provider_listing_id": "100",
        "canonical_url": "https://flatfox.ch/en/flat/a/100/",
        "title": "Studio",
        "content_hash": "h",
    }
    base.update(overrides)
    return Listing(**base)


async def test_get_by_provider_id_roundtrip(db):
    async with session_scope() as session:
        session.add(_listing())
    async with session_scope() as session:
        found = await ListingRepository(session).get_by_provider_id("flatfox", "100")
        assert found is not None
        assert found.canonical_url.endswith("/100/")
        assert await ListingRepository(session).get_by_provider_id("flatfox", "999") is None


async def test_max_provider_numeric_id_is_the_incremental_cursor(db):
    async with session_scope() as session:
        session.add(_listing(provider_listing_id="100"))
        session.add(_listing(provider_listing_id="305", canonical_url="https://flatfox.ch/en/flat/a/305/"))
        # Non-numeric ids from other providers must not break the cursor.
        session.add(
            _listing(provider="immobilier_ch", provider_listing_id="abc",
                     canonical_url="https://www.immobilier.ch/x-abc")
        )
    async with session_scope() as session:
        repo = ListingRepository(session)
        assert await repo.max_provider_numeric_id("flatfox") == 305
        assert await repo.max_provider_numeric_id("immobilier_ch") == 0


async def test_unique_constraint_blocks_duplicate_provider_records(db):
    from sqlalchemy.exc import IntegrityError

    async with session_scope() as session:
        session.add(_listing())
    with pytest.raises(IntegrityError):
        async with session_scope() as session:
            session.add(_listing())


async def test_latest_matches_excludes_ignored(db):
    async with session_scope() as session:
        session.add(_listing(provider_listing_id="1", matched=True))
        session.add(
            _listing(provider_listing_id="2", matched=True, ignored=True,
                     canonical_url="https://flatfox.ch/en/flat/a/2/")
        )
        session.add(
            _listing(provider_listing_id="3", matched=False,
                     canonical_url="https://flatfox.ch/en/flat/a/3/")
        )
    async with session_scope() as session:
        rows = await ListingRepository(session).latest_matches()
        assert [r.provider_listing_id for r in rows] == ["1"]


async def test_provider_health_success_resets_failures(db):
    async with session_scope() as session:
        repo = ProviderRepository(session)
        await repo.record_failure("flatfox", "boom", disable_threshold=5)
        await repo.record_failure("flatfox", "boom", disable_threshold=5)
    async with session_scope() as session:
        health = await ProviderRepository(session).get_or_create("flatfox")
        assert health.consecutive_failures == 2

    async with session_scope() as session:
        await ProviderRepository(session).record_success("flatfox", 120.0)
    async with session_scope() as session:
        health = await ProviderRepository(session).get_or_create("flatfox")
        assert health.consecutive_failures == 0
        assert health.last_error is None
        assert health.average_response_time_ms == pytest.approx(120.0)


async def test_muted_provider_can_be_re_enabled(db):
    async with session_scope() as session:
        await ProviderRepository(session).set_enabled("flatfox", False)
    async with session_scope() as session:
        assert (await ProviderRepository(session).get_or_create("flatfox")).enabled is False
    async with session_scope() as session:
        await ProviderRepository(session).set_enabled("flatfox", True)
    async with session_scope() as session:
        assert (await ProviderRepository(session).get_or_create("flatfox")).enabled is True


async def test_state_repository_bool_roundtrip(db):
    async with session_scope() as session:
        repo = StateRepository(session)
        assert await repo.get_bool("missing", default=False) is False
        await repo.set_bool("flag", True)
    async with session_scope() as session:
        assert await StateRepository(session).get_bool("flag") is True


async def test_last_success_at_returns_aware_utc(db):
    """Timestamps read back must be timezone-aware for safe arithmetic."""
    from app.models.provider import SearchCycle

    async with session_scope() as session:
        CycleRepository(session).add(
            SearchCycle(cycle_id="c1", provider=None, started_at=utcnow(), finished_at=utcnow())
        )
    async with session_scope() as session:
        last = await CycleRepository(session).last_success_at()
        assert last is not None
        assert last.tzinfo is not None
        assert (utcnow() - last).total_seconds() < 60
