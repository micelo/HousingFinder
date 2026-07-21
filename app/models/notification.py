from __future__ import annotations

import datetime as dt
from enum import StrEnum

from sqlalchemy import DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class NotificationType(StrEnum):
    NEW_LISTING = "new_listing"
    PRICE_DROP = "price_drop"
    AVAILABILITY_CHANGED = "availability_changed"
    BECAME_AVAILABLE = "became_available"
    SCORE_IMPROVED = "score_improved"
    ADMIN_ALERT = "admin_alert"


class NotificationStatus(StrEnum):
    SENT = "sent"
    FAILED = "failed"


class Notification(Base):
    """Record of every Telegram send, used to suppress duplicates.

    The (listing_id, notification_type, content_hash) triple is unique, so the
    same change can never notify twice even across restarts.
    """

    __tablename__ = "notifications"
    __table_args__ = (
        Index(
            "uq_notification_listing_type_hash",
            "listing_id",
            "notification_type",
            "content_hash",
            unique=True,
        ),
        Index("ix_notifications_sent_at", "sent_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    listing_id: Mapped[int | None] = mapped_column(Integer, index=True)
    notification_type: Mapped[str] = mapped_column(String(32), nullable=False)
    telegram_chat_id: Mapped[str] = mapped_column(String(64), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    sent_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    telegram_message_id: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default=NotificationStatus.SENT, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text)
