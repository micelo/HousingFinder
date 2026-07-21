from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.provider import GeoCache


class GeoCacheRepository:
    """Persistent cache for geocoding and commute lookups."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, key: str) -> GeoCache | None:
        return await self.session.scalar(select(GeoCache).where(GeoCache.key == key))

    async def put(
        self,
        key: str,
        kind: str,
        *,
        latitude: float | None = None,
        longitude: float | None = None,
        minutes: int | None = None,
        resolved: bool = False,
    ) -> GeoCache:
        entry = await self.get(key)
        if entry is None:
            entry = GeoCache(key=key, kind=kind)
            self.session.add(entry)
        entry.latitude = latitude
        entry.longitude = longitude
        entry.minutes = minutes
        entry.resolved = resolved
        await self.session.flush()
        return entry
