"""Telegram command and inline-button handling.

Administrative commands are restricted to an allowlist of chat IDs. Updates
from anyone else are acknowledged and dropped.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from app.config import AppConfig, Secrets
from app.database import session_scope
from app.logging import get_logger
from app.models.base import utcnow
from app.repositories.listing_repository import ListingRepository
from app.repositories.notification_repository import NotificationRepository
from app.repositories.provider_repository import CycleRepository, ProviderRepository, StateRepository
from app.telegram.client import TelegramClient, TelegramError
from app.telegram.formatter import esc, format_listing_message

logger = get_logger(__name__)

PAUSED_KEY = "scheduler_paused"
UPDATE_OFFSET_KEY = "telegram_update_offset"

HELP_TEXT = (
    "<b>HousingMonitor commands</b>\n\n"
    "/status — service and provider health\n"
    "/latest — most recent matching listings\n"
    "/search — run a search cycle now\n"
    "/providers — provider health details\n"
    "/pause — pause scheduled searches\n"
    "/resume — resume scheduled searches\n"
    "/help — this message"
)


class CommandHandler:
    """Polls getUpdates and executes allowed commands."""

    def __init__(
        self,
        client: TelegramClient,
        config: AppConfig,
        secrets: Secrets,
        trigger_search: Any = None,
    ) -> None:
        self.client = client
        self.config = config
        self.secrets = secrets
        # Callable injected by the scheduler so /search can run a cycle.
        self._trigger_search = trigger_search

    def _is_admin(self, chat_id: int) -> bool:
        allowed = set(self.config.telegram.admin_chat_ids)
        if self.secrets.telegram_chat_id.lstrip("-").isdigit():
            allowed.add(int(self.secrets.telegram_chat_id))
        return chat_id in allowed

    async def poll_once(self) -> int:
        """Fetch and handle pending updates. Returns how many were handled."""
        if not self.config.telegram.poll_commands:
            return 0

        async with session_scope() as session:
            offset_raw = await StateRepository(session).get(UPDATE_OFFSET_KEY)
        offset = int(offset_raw) if offset_raw and offset_raw.lstrip("-").isdigit() else None

        try:
            updates = await self.client.get_updates(offset=offset, timeout=0)
        except TelegramError as exc:
            logger.warning("commands.poll_failed", error=str(exc))
            return 0

        handled = 0
        highest = offset - 1 if offset is not None else -1
        for update in updates:
            highest = max(highest, int(update.get("update_id", -1)))
            try:
                await self._dispatch(update)
                handled += 1
            except Exception as exc:
                logger.warning("commands.handler_failed", error=str(exc))

        if updates:
            async with session_scope() as session:
                # +1 so Telegram stops returning the updates we just consumed.
                await StateRepository(session).set(UPDATE_OFFSET_KEY, str(highest + 1))
        return handled

    async def _dispatch(self, update: dict[str, Any]) -> None:
        if "callback_query" in update:
            await self._handle_callback(update["callback_query"])
            return

        message = update.get("message")
        if not message:
            return
        chat_id = int(message.get("chat", {}).get("id", 0))
        text = (message.get("text") or "").strip()
        if not text.startswith("/"):
            return

        command = text.split()[0].lstrip("/").split("@")[0].lower()

        if not self._is_admin(chat_id):
            logger.warning("commands.unauthorized", chat_id=chat_id, command=command)
            await self.client.send_message(str(chat_id), "Not authorised.")
            return

        handlers = {
            "status": self._cmd_status,
            "latest": self._cmd_latest,
            "search": self._cmd_search,
            "providers": self._cmd_providers,
            "pause": self._cmd_pause,
            "resume": self._cmd_resume,
            "help": self._cmd_help,
            "start": self._cmd_help,
        }
        handler = handlers.get(command)
        if handler is None:
            await self.client.send_message(str(chat_id), "Unknown command. Try /help")
            return
        await handler(str(chat_id))

    async def _handle_callback(self, callback: dict[str, Any]) -> None:
        data = callback.get("data") or ""
        chat_id = int(callback.get("message", {}).get("chat", {}).get("id", 0))
        callback_id = callback.get("id", "")

        if not self._is_admin(chat_id):
            await self.client.answer_callback_query(callback_id, "Not authorised.")
            return

        action, _, target = data.partition(":")
        reply = "Done"

        async with session_scope() as session:
            if action in ("ignore", "applied") and target.isdigit():
                listing = await ListingRepository(session).get_by_id(int(target))
                if listing is None:
                    reply = "Listing not found"
                elif action == "ignore":
                    listing.ignored = True
                    reply = "Listing ignored"
                else:
                    listing.applied = True
                    reply = "Marked as applied"
            elif action == "mute" and target:
                await ProviderRepository(session).set_enabled(target, False)
                reply = f"Muted {target}"
            else:
                reply = "Unknown action"

        await self.client.answer_callback_query(callback_id, reply)

    # ---- command implementations -------------------------------------

    async def _cmd_help(self, chat_id: str) -> None:
        await self.client.send_message(chat_id, HELP_TEXT)

    async def _cmd_status(self, chat_id: str) -> None:
        async with session_scope() as session:
            listings = ListingRepository(session)
            total = await listings.count_all()
            matched = await listings.count_matched()
            paused = await StateRepository(session).get_bool(PAUSED_KEY)
            last_cycle = await CycleRepository(session).last_success_at()
            sent_24h = await NotificationRepository(session).sent_since(utcnow() - dt.timedelta(days=1))
            health = await ProviderRepository(session).all()

        enabled = sum(1 for h in health if h.enabled)
        lines = [
            "<b>HousingMonitor status</b>",
            "",
            f"State: {'⏸ paused' if paused else '▶ running'}",
            f"Interval: {self.config.scheduler.interval_minutes} min",
            f"Last cycle: {esc(last_cycle.isoformat(timespec='seconds')) if last_cycle else 'never'}",
            f"Listings stored: {total}",
            f"Matching listings: {matched}",
            f"Notifications (24h): {sent_24h}",
            f"Providers enabled: {enabled}/{len(health) or len(self.config.enabled_providers())}",
            f"Max rent: {self.config.search.max_total_rent_chf:.0f} CHF",
        ]
        await self.client.send_message(chat_id, "\n".join(lines))

    async def _cmd_providers(self, chat_id: str) -> None:
        async with session_scope() as session:
            health = await ProviderRepository(session).all()

        if not health:
            await self.client.send_message(chat_id, "No provider health recorded yet.")
            return

        lines = ["<b>Provider health</b>", ""]
        for h in sorted(health, key=lambda x: x.provider):
            mark = "✅" if h.enabled else ("🛑 auto-disabled" if h.auto_disabled else "🔕 muted")
            lines.append(f"<b>{esc(h.provider)}</b> {mark}")
            if h.last_success_at:
                lines.append(f"  last ok: {esc(h.last_success_at.isoformat(timespec='seconds'))}")
            if h.consecutive_failures:
                lines.append(f"  consecutive failures: {h.consecutive_failures}")
            if h.average_response_time_ms:
                lines.append(f"  avg response: {h.average_response_time_ms:.0f} ms")
            if h.last_error:
                lines.append(f"  last error: {esc(h.last_error[:160])}")
            lines.append("")
        await self.client.send_message(chat_id, "\n".join(lines))

    async def _cmd_latest(self, chat_id: str) -> None:
        async with session_scope() as session:
            rows = await ListingRepository(session).latest_matches(limit=5)

        if not rows:
            await self.client.send_message(chat_id, "No matching listings yet.")
            return
        for listing in rows:
            await self.client.send_message(chat_id, format_listing_message(listing))

    async def _cmd_pause(self, chat_id: str) -> None:
        async with session_scope() as session:
            await StateRepository(session).set_bool(PAUSED_KEY, True)
        await self.client.send_message(chat_id, "⏸ Scheduled searches paused.")

    async def _cmd_resume(self, chat_id: str) -> None:
        async with session_scope() as session:
            await StateRepository(session).set_bool(PAUSED_KEY, False)
        await self.client.send_message(chat_id, "▶ Scheduled searches resumed.")

    async def _cmd_search(self, chat_id: str) -> None:
        if self._trigger_search is None:
            await self.client.send_message(chat_id, "Search trigger unavailable.")
            return
        await self.client.send_message(chat_id, "🔍 Running a search cycle…")
        stats = await self._trigger_search()
        await self.client.send_message(
            chat_id,
            "Cycle finished.\n"
            f"Found: {stats.get('listings_found', 0)}\n"
            f"New: {stats.get('new_listings', 0)}\n"
            f"Updated: {stats.get('updated_listings', 0)}\n"
            f"Matching: {stats.get('matching_listings', 0)}\n"
            f"Notifications: {stats.get('notifications_sent', 0)}",
        )
