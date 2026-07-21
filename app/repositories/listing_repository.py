from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import utcnow
from app.models.listing import Listing


class ListingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_provider_id(self, provider: str, provider_listing_id: str) -> Listing | None:
        return await self.session.scalar(
            select(Listing).where(
                Listing.provider == provider,
                Listing.provider_listing_id == provider_listing_id,
            )
        )

    async def get_by_id(self, listing_id: int) -> Listing | None:
        return await self.session.get(Listing, listing_id)

    async def recent_candidates(self, days: int = 45, limit: int = 800) -> list[Listing]:
        """Pool of recent listings to compare against for deduplication."""
        cutoff = utcnow() - dt.timedelta(days=days)
        rows = await self.session.scalars(
            select(Listing)
            .where(Listing.last_seen_at >= cutoff)
            .order_by(Listing.last_seen_at.desc())
            .limit(limit)
        )
        return list(rows)

    async def latest_matches(self, limit: int = 5) -> list[Listing]:
        rows = await self.session.scalars(
            select(Listing)
            .where(Listing.matched.is_(True), Listing.ignored.is_(False))
            .order_by(Listing.first_seen_at.desc())
            .limit(limit)
        )
        return list(rows)

    async def max_provider_numeric_id(self, provider: str) -> int:
        """Highest numeric provider id stored, used as an incremental cursor."""
        rows = await self.session.scalars(
            select(Listing.provider_listing_id).where(Listing.provider == provider)
        )
        best = 0
        for value in rows:
            if value.isdigit():
                best = max(best, int(value))
        return best

    async def count_matched(self) -> int:
        rows = await self.session.scalars(select(Listing.id).where(Listing.matched.is_(True)))
        return len(list(rows))

    async def count_all(self) -> int:
        rows = await self.session.scalars(select(Listing.id))
        return len(list(rows))

    def add(self, listing: Listing) -> None:
        self.session.add(listing)

    async def flush(self) -> None:
        await self.session.flush()
