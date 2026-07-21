"""Telegram Bot API client.

Direct API calls over httpx; no bot framework is needed for the small
surface we use (sendMessage, sendPhoto, getUpdates, answerCallbackQuery).
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.logging import get_logger

logger = get_logger(__name__)

API_BASE = "https://api.telegram.org"


class TelegramError(Exception):
    """Telegram responded with ok:false."""


class TelegramClient:
    def __init__(
        self,
        token: str,
        *,
        timeout_seconds: float = 20.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._token = token
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=f"{API_BASE}/bot{token}",
            timeout=httpx.Timeout(timeout_seconds, connect=10.0),
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _call(self, method: str, payload: dict[str, Any], retries: int = 3) -> dict[str, Any]:
        """POST with bounded retries and exponential backoff."""
        delay = 1.0
        last_error: Exception | None = None

        for attempt in range(1, retries + 1):
            try:
                response = await self._client.post(f"/{method}", json=payload)

                # Honour Telegram's own throttling instruction.
                if response.status_code == 429:
                    retry_after = int(response.json().get("parameters", {}).get("retry_after", delay))
                    await asyncio.sleep(min(retry_after, 60))
                    continue

                response.raise_for_status()
                data = response.json()
                if not data.get("ok"):
                    raise TelegramError(data.get("description", "unknown Telegram error"))
                return data
            except (httpx.HTTPError, TelegramError) as exc:
                last_error = exc
                if attempt == retries:
                    break
                await asyncio.sleep(delay)
                delay *= 2

        raise TelegramError(f"{method} failed after {retries} attempts: {last_error}")

    async def get_me(self) -> dict[str, Any]:
        return (await self._call("getMe", {}))["result"]

    async def send_message(
        self,
        chat_id: str,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        disable_preview: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": disable_preview,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return (await self._call("sendMessage", payload))["result"]

    async def send_photo(
        self,
        chat_id: str,
        photo: str,
        caption: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "photo": photo,
            "caption": caption,
            "parse_mode": "HTML",
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return (await self._call("sendPhoto", payload))["result"]

    async def get_updates(self, offset: int | None = None, timeout: int = 0) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            payload["offset"] = offset
        # Short retry budget: command polling should not stall the scheduler.
        return (await self._call("getUpdates", payload, retries=1))["result"]

    async def answer_callback_query(self, callback_query_id: str, text: str = "") -> None:
        await self._call(
            "answerCallbackQuery", {"callback_query_id": callback_query_id, "text": text[:200]}, retries=1
        )
