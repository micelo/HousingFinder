from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import as_utc, utcnow
from app.models.notification import Notification, NotificationStatus
from app.models.provider import AdminAlert


class NotificationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def already_sent(self, listing_id: int, notification_type: str, content_hash: str) -> bool:
        """True when this exact change was already delivered successfully."""
        existing = await self.session.scalar(
            select(Notification).where(
                Notification.listing_id == listing_id,
                Notification.notification_type == notification_type,
                Notification.content_hash == content_hash,
                Notification.status == NotificationStatus.SENT,
            )
        )
        return existing is not None

    async def record(
        self,
        *,
        listing_id: int | None,
        notification_type: str,
        telegram_chat_id: str,
        content_hash: str,
        telegram_message_id: int | None = None,
        status: str = NotificationStatus.SENT,
        error_message: str | None = None,
    ) -> Notification:
        notification = Notification(
            listing_id=listing_id,
            notification_type=notification_type,
            telegram_chat_id=telegram_chat_id,
            content_hash=content_hash,
            telegram_message_id=telegram_message_id,
            status=status,
            error_message=error_message,
        )
        self.session.add(notification)
        await self.session.flush()
        return notification

    async def sent_since(self, since: dt.datetime) -> int:
        rows = await self.session.scalars(
            select(Notification.id).where(
                Notification.sent_at >= since,
                Notification.status == NotificationStatus.SENT,
            )
        )
        return len(list(rows))

    async def should_send_admin_alert(self, key: str, cooldown_minutes: int) -> bool:
        """Rate-limits administrator alerts so transient errors do not spam."""
        now = utcnow()
        alert = await self.session.get(AdminAlert, key)
        if alert is None:
            self.session.add(AdminAlert(key=key, last_sent_at=now))
            await self.session.flush()
            return True
        if (now - as_utc(alert.last_sent_at)) < dt.timedelta(minutes=cooldown_minutes):
            return False
        alert.last_sent_at = now
        await self.session.flush()
        return True
