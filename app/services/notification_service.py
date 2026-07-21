"""Telegram notification dispatch with duplicate suppression.

Every send is recorded against (listing_id, type, content_hash), and that
record is checked first, so the same listing/change can never be sent twice
even across restarts.
"""

from __future__ import annotations

from app.config import AppConfig, Secrets
from app.logging import get_logger
from app.models.listing import Listing
from app.models.notification import NotificationStatus, NotificationType
from app.repositories.notification_repository import NotificationRepository
from app.telegram.client import TelegramClient, TelegramError
from app.telegram.formatter import (
    build_listing_keyboard,
    format_admin_alert,
    format_listing_message,
    safe_url,
)

logger = get_logger(__name__)


class NotificationService:
    def __init__(
        self,
        client: TelegramClient,
        repo: NotificationRepository,
        config: AppConfig,
        secrets: Secrets,
    ) -> None:
        self.client = client
        self.repo = repo
        self.config = config
        self.secrets = secrets

    async def notify_listing(
        self,
        listing: Listing,
        notification_type: str = NotificationType.NEW_LISTING,
        unknown_fields: list[str] | None = None,
    ) -> bool:
        """Send one listing notification. Returns True when actually sent."""
        if not self.config.telegram.enabled:
            return False
        chat_id = self.secrets.telegram_chat_id
        if not chat_id:
            logger.warning("notify.skipped.no_chat_id")
            return False
        if listing.ignored:
            return False

        if await self.repo.already_sent(listing.id, notification_type, listing.content_hash):
            logger.debug("notify.suppressed.duplicate", listing_id=listing.id, type=notification_type)
            return False

        text = format_listing_message(listing, notification_type, unknown_fields)
        keyboard = build_listing_keyboard(listing)
        image = next((u for u in listing.image_list() if safe_url(u)), None)

        try:
            if image and self.config.telegram.send_photos:
                try:
                    result = await self.client.send_photo(chat_id, image, text, reply_markup=keyboard)
                except TelegramError:
                    # A rejected image must not cost us the notification.
                    result = await self.client.send_message(chat_id, text, reply_markup=keyboard)
            else:
                result = await self.client.send_message(chat_id, text, reply_markup=keyboard)
        except TelegramError as exc:
            logger.error("notify.failed", listing_id=listing.id, error=str(exc))
            await self.repo.record(
                listing_id=listing.id,
                notification_type=notification_type,
                telegram_chat_id=chat_id,
                content_hash=listing.content_hash,
                status=NotificationStatus.FAILED,
                error_message=str(exc)[:2000],
            )
            return False

        await self.repo.record(
            listing_id=listing.id,
            notification_type=notification_type,
            telegram_chat_id=chat_id,
            content_hash=listing.content_hash,
            telegram_message_id=result.get("message_id"),
        )
        logger.info("notify.sent", listing_id=listing.id, type=notification_type, score=listing.match_score)
        return True

    async def send_admin_alert(self, key: str, title: str, detail: str) -> bool:
        """Alert the administrator, rate-limited per `key`."""
        if not self.config.telegram.enabled:
            return False
        chat_id = self.secrets.telegram_chat_id
        if not chat_id:
            return False

        if not await self.repo.should_send_admin_alert(key, self.config.telegram.admin_alert_cooldown_minutes):
            return False

        try:
            await self.client.send_message(chat_id, format_admin_alert(title, detail))
        except TelegramError as exc:
            logger.error("admin_alert.failed", key=key, error=str(exc))
            return False
        logger.info("admin_alert.sent", key=key)
        return True

    async def send_text(self, text: str) -> bool:
        chat_id = self.secrets.telegram_chat_id
        if not chat_id or not self.config.telegram.enabled:
            return False
        try:
            await self.client.send_message(chat_id, text)
            return True
        except TelegramError as exc:
            logger.error("send_text.failed", error=str(exc))
            return False
