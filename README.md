# HouseWatcher

A Python app that monitors multiple real estate websites for new listings matching
your custom filters (price, location, size, rooms, etc.) and sends instant
notifications via Telegram when a match is found. Designed to run as a
long-lived background service on a Linux VPS.

## Status

- ✅ App skeleton, routers, config, and filter model
- ✅ Telegram notification service (this is what actually sends you messages)
- ⏳ Site scrapers (Homegate, ImmoScout24, Comparis, ...) — not implemented yet
- ⏳ Listing persistence / dedup database — not implemented yet

## Architecture

```
main.py                        entrypoint — runs uvicorn
app/
  main.py                      FastAPI app + lifespan (starts Telegram + background worker)
  config.py                    Settings loaded from env / .env
  models.py                    Listing + FilterSettings (with matching logic)
  filters_store.py             in-memory filter storage (DB later)
  dependencies.py              FastAPI dependency helpers
  worker.py                    background polling loop (currently idles — no scrapers registered yet)
  services/
    telegram_service.py        sends formatted listing notifications via the Telegram Bot API
  scrapers/
    base.py                    interface future site scrapers will implement
  routers/
    health.py                  GET /health
    notifications.py           POST /notifications/test, /notifications/test-listing
    filters.py                 GET/PUT/DELETE /filters
scripts/
  get_telegram_chat_id.py      one-off helper to find your chat_id
deploy/
  housingfinder.service        systemd unit for running on a VPS
```

The FastAPI app exists mainly to give you HTTP endpoints for testing and
managing filters; the actual "runs in the background" behavior is the
`Worker` loop started in `app.main`'s lifespan, which will call scrapers on
an interval and push matches to Telegram once scrapers exist.

## Setup

1. Create a bot with [@BotFather](https://t.me/BotFather) on Telegram and copy the token it gives you.
2. Send your new bot any message (so it can see your chat).
3. Copy `.env.example` to `.env` and fill in `TELEGRAM_BOT_TOKEN`.
4. Run `python scripts/get_telegram_chat_id.py` to find your `chat_id`, then add it to `.env` too.
5. Install dependencies and run:

```bash
pip install -r requirements.txt
python main.py
```

On startup the app verifies the bot token and sends you a "✅ HouseWatcher
started" message. Then try:

```bash
curl -X POST http://127.0.0.1:8000/notifications/test-listing
```

You should get a formatted listing message on Telegram.

## Deploying to a Linux VPS

```bash
# on the VPS
git clone <your-repo-url> /opt/housingfinder
cd /opt/housingfinder
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # then edit in your real token/chat_id

sudo cp deploy/housingfinder.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now housingfinder
sudo journalctl -u housingfinder -f   # tail logs
```

## Tech stack

- Python 3.12+ / FastAPI / uvicorn
- httpx (calls the Telegram Bot API directly, no extra bot framework)
- pydantic-settings for config
- systemd for background execution on the VPS (Docker can be added later if preferred)
