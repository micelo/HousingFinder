"""One-off helper to discover your Telegram chat_id.

Usage:
    1. Open Telegram, find your bot (the one BotFather gave you a token for),
       and send it any message (e.g. "hi").
    2. Set TELEGRAM_BOT_TOKEN in your environment or .env file.
    3. Run: python scripts/get_telegram_chat_id.py
"""

import asyncio
import os

import httpx
from dotenv import load_dotenv

load_dotenv()


async def main() -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    async with httpx.AsyncClient(base_url=f"https://api.telegram.org/bot{token}") as client:
        response = await client.get("/getUpdates")
        response.raise_for_status()
        data = response.json()

    updates = data.get("result", [])
    if not updates:
        print("No messages found yet. Send your bot a message on Telegram, then re-run this script.")
        return

    seen_chat_ids = set()
    for update in updates:
        message = update.get("message") or update.get("channel_post")
        if not message:
            continue
        chat = message["chat"]
        if chat["id"] in seen_chat_ids:
            continue
        seen_chat_ids.add(chat["id"])
        name = chat.get("username") or chat.get("title") or chat.get("first_name") or "?"
        print(f"chat_id={chat['id']}  (type={chat.get('type')}, name={name})")


if __name__ == "__main__":
    asyncio.run(main())
