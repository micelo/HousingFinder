from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def utcnow() -> dt.datetime:
    """Timezone-aware UTC now. All timestamps are stored in UTC."""
    return dt.datetime.now(dt.UTC)


def as_utc(value: dt.datetime | None) -> dt.datetime | None:
    """Force a timestamp read back from the database into aware UTC.

    Not every driver round-trips tzinfo (SQLite drops it), so any datetime
    loaded from storage is normalised before arithmetic.
    """
    if value is None:
        return None
    return value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)
