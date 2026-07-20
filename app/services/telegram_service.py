import logging
from html import escape

import httpx

from app.config import Settings
from app.models import Listing

logger = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"


class TelegramAPIError(Exception):
    """Raised when the Telegram Bot API responds with ok: false."""


class TelegramService:
    """Sends housing-listing notifications to your Telegram chat via the Bot API.

    One instance holds one long-lived HTTP client, so it should be created
    once (see app.main's lifespan) and closed on shutdown via aclose().
    """

    def __init__(self, settings: Settings):
        self._chat_id = settings.telegram_chat_id
        self._client = httpx.AsyncClient(
            base_url=f"{TELEGRAM_API_BASE}/bot{settings.telegram_bot_token}",
            timeout=10.0,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get_me(self) -> dict:
        """Verifies the bot token is valid and returns the bot's own user info."""
        data = await self._call("getMe", {})
        return data["result"]

    async def send_text(self, text: str, disable_preview: bool = False) -> None:
        await self._call(
            "sendMessage",
            {
                "chat_id": self._chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": disable_preview,
            },
        )

    async def send_listing(self, listing: Listing, matched_filter: str | None = None) -> None:
        """Notifies about a single listing, with a photo if one is available."""
        text = self._format_listing(listing, matched_filter)

        if listing.image_url:
            try:
                await self._call(
                    "sendPhoto",
                    {
                        "chat_id": self._chat_id,
                        "photo": listing.image_url,
                        "caption": text,
                        "parse_mode": "HTML",
                    },
                )
                return
            except (httpx.HTTPStatusError, TelegramAPIError):
                logger.warning("Failed to send photo for listing %s, falling back to text", listing.id)

        await self.send_text(text)

    def _format_listing(self, listing: Listing, matched_filter: str | None) -> str:
        lines = [f"🏠 <b>{escape(listing.title)}</b>"]

        if listing.price_chf is not None:
            lines.append(f"💰 CHF {listing.price_chf:,.0f}".replace(",", "'"))

        details = []
        if listing.rooms is not None:
            details.append(f"{listing.rooms:g} rooms")
        if listing.size_sqm is not None:
            details.append(f"{listing.size_sqm:.0f} m²")
        if details:
            lines.append("📐 " + " · ".join(details))

        lines.append(f"📍 {escape(listing.location)}")
        lines.append(f"🌐 {escape(listing.source)}")

        if matched_filter:
            lines.append(f"🔎 matched filter: {escape(matched_filter)}")

        lines.append(f'<a href="{escape(listing.url)}">View listing</a>')
        return "\n".join(lines)

    async def _call(self, method: str, payload: dict) -> dict:
        response = await self._client.post(f"/{method}", json=payload)
        response.raise_for_status()
        data = response.json()
        if not data.get("ok", False):
            raise TelegramAPIError(data.get("description", "unknown Telegram API error"))
        return data
