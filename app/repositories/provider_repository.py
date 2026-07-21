from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import as_utc, utcnow
from app.models.provider import AppState, ProviderHealth, SchedulerLock, SearchCycle


class ProviderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_or_create(self, provider: str) -> ProviderHealth:
        health = await self.session.get(ProviderHealth, provider)
        if health is None:
            health = ProviderHealth(provider=provider)
            self.session.add(health)
            await self.session.flush()
        return health

    async def all(self) -> list[ProviderHealth]:
        return list(await self.session.scalars(select(ProviderHealth)))

    async def record_success(self, provider: str, duration_ms: float) -> ProviderHealth:
        health = await self.get_or_create(provider)
        health.last_success_at = utcnow()
        health.consecutive_failures = 0
        health.last_error = None
        health.auto_disabled = False
        # Exponential moving average keeps this cheap and stable.
        previous = health.average_response_time_ms
        health.average_response_time_ms = duration_ms if previous is None else 0.7 * previous + 0.3 * duration_ms
        health.updated_at = utcnow()
        await self.session.flush()
        return health

    async def record_failure(self, provider: str, error: str, disable_threshold: int) -> ProviderHealth:
        health = await self.get_or_create(provider)
        health.last_failure_at = utcnow()
        health.consecutive_failures += 1
        health.last_error = error[:2000]
        if health.consecutive_failures >= disable_threshold:
            health.enabled = False
            health.auto_disabled = True
        health.updated_at = utcnow()
        await self.session.flush()
        return health

    async def set_enabled(self, provider: str, enabled: bool) -> ProviderHealth:
        health = await self.get_or_create(provider)
        health.enabled = enabled
        if enabled:
            health.consecutive_failures = 0
            health.auto_disabled = False
        health.updated_at = utcnow()
        await self.session.flush()
        return health


class StateRepository:
    """Key/value runtime state (pause flag, provider cursors)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, key: str) -> str | None:
        row = await self.session.get(AppState, key)
        return row.value if row else None

    async def set(self, key: str, value: str) -> None:
        row = await self.session.get(AppState, key)
        if row is None:
            row = AppState(key=key, value=value)
            self.session.add(row)
        else:
            row.value = value
            row.updated_at = utcnow()
        await self.session.flush()

    async def get_bool(self, key: str, default: bool = False) -> bool:
        value = await self.get(key)
        return default if value is None else value == "1"

    async def set_bool(self, key: str, value: bool) -> None:
        await self.set(key, "1" if value else "0")


class LockRepository:
    """Database-backed advisory lock preventing overlapping cycles."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def acquire(self, name: str, holder: str, stale_after_minutes: int) -> bool:
        now = utcnow()
        # SELECT ... FOR UPDATE serialises competing replicas.
        lock = await self.session.get(SchedulerLock, name, with_for_update=True)
        if lock is None:
            lock = SchedulerLock(name=name, holder=holder, acquired_at=now, heartbeat_at=now, locked=True)
            self.session.add(lock)
            await self.session.flush()
            return True

        if lock.locked:
            beat = as_utc(lock.heartbeat_at or lock.acquired_at)
            fresh = beat is not None and (now - beat) < dt.timedelta(minutes=stale_after_minutes)
            if fresh:
                return False
            # Previous holder died without releasing; take it over.

        lock.holder = holder
        lock.acquired_at = now
        lock.heartbeat_at = now
        lock.locked = True
        await self.session.flush()
        return True

    async def heartbeat(self, name: str, holder: str) -> None:
        lock = await self.session.get(SchedulerLock, name)
        if lock is not None and lock.holder == holder:
            lock.heartbeat_at = utcnow()
            await self.session.flush()

    async def release(self, name: str, holder: str) -> None:
        lock = await self.session.get(SchedulerLock, name, with_for_update=True)
        if lock is not None and lock.holder == holder:
            lock.locked = False
            lock.heartbeat_at = utcnow()
            await self.session.flush()


class CycleRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def add(self, cycle: SearchCycle) -> None:
        self.session.add(cycle)

    async def recent(self, limit: int = 5) -> list[SearchCycle]:
        rows = await self.session.scalars(
            select(SearchCycle)
            .where(SearchCycle.provider.is_(None))
            .order_by(SearchCycle.started_at.desc())
            .limit(limit)
        )
        return list(rows)

    async def last_success_at(self) -> dt.datetime | None:
        row = await self.session.scalar(
            select(SearchCycle)
            .where(SearchCycle.provider.is_(None), SearchCycle.finished_at.is_not(None))
            .order_by(SearchCycle.started_at.desc())
            .limit(1)
        )
        return as_utc(row.finished_at) if row else None
