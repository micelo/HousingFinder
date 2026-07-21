"""One-off helper to discover your Telegram chat_id.

Usage:
    1. Open Telegram, find your bot, and send it any message (e.g. "hi").
    2. Put TELEGRAM_BOT_TOKEN in your .env file.
    3. Run: python scripts/get_telegram_chat_id.py

Prints every chat that has messaged the bot. Put the id you want into
TELEGRAM_CHAT_ID in .env.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_secrets  # noqa: E402


async def main() -> int:
    token = get_secrets().telegram_bot_token
    if not token:
        print("TELEGRAM_BOT_TOKEN is not set (check your .env file).", file=sys.stderr)
        return 1

    async with httpx.AsyncClient(base_url=f"https://api.telegram.org/bot{token}", timeout=20) as client:
        response = await client.get("/getUpdates")
        response.raise_for_status()
        payload = response.json()

    if not payload.get("ok"):
        print(f"Telegram error: {payload.get('description')}", file=sys.stderr)
        return 1

    updates = payload.get("result", [])
    if not updates:
        print("No messages yet. Send your bot a message on Telegram, then re-run this script.")
        return 0

    seen: set[int] = set()
    for update in updates:
        message = update.get("message") or update.get("channel_post")
        if not message:
            continue
        chat = message["chat"]
        if chat["id"] in seen:
            continue
        seen.add(chat["id"])
        label = chat.get("username") or chat.get("title") or chat.get("first_name") or "?"
        print(f"chat_id={chat['id']}  (type={chat.get('type')}, name={label})")

    if not seen:
        print("No chats found in the pending updates.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
