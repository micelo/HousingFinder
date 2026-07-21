# HousingMonitor

A background service that watches Swiss housing sites for rentals near
**EPFL** and sends matching listings to Telegram.

It runs headless on a Linux VPS — no web UI, no browser. A single async
process polls providers on a schedule, filters and scores results, stores
everything in PostgreSQL, and notifies you only about listings that are
genuinely new or have materially changed.

```
🏠 New EPFL housing match

Title: Studio in Ecublens
Rent: CHF 1'100/month
Additional costs: CHF 80
Total: CHF 1'180/month
Rooms: 1
Type: Studio
Location: Ecublens
Distance to EPFL: 2.4 km
Commute (est.): 11 min
Available from: September 1, 2026
Available until: December 31, 2026
Match score: 92/100
Provider: flatfox

Open listing
```

## Status

| Area | State |
|---|---|
| Search pipeline, scoring, dedup, notifications | ✅ working |
| PostgreSQL + Alembic migrations | ✅ working |
| Scheduler with multi-replica locking | ✅ working |
| Telegram notifications, buttons, commands | ✅ working |
| Docker Compose + systemd deployment | ✅ provided |
| Tests | ✅ 121 passing |
| **Flatfox** (public JSON API) | ✅ implemented |
| **immobilier.ch** (schema.org JSON-LD) | ✅ implemented |
| Homegate, ImmoScout24, WGZimmer, Anibis, … | ❌/⏸ see [docs/PROVIDERS.md](docs/PROVIDERS.md) |

Several sites in the original brief turned out to be **not legally or
technically available** — WGZimmer's search sits behind a CAPTCHA, Homegate
returns 403, Anibis serves an anti-bot page, and the UNIL–EPFL portal needs
authentication. Each verdict, with the evidence behind it, is documented in
[docs/PROVIDERS.md](docs/PROVIDERS.md). Nothing was worked around.

## Documentation

* [docs/DESIGN.md](docs/DESIGN.md) — architecture, cycle, scoring, reliability
* [docs/PROVIDERS.md](docs/PROVIDERS.md) — per-provider feasibility and evidence
* [docs/SECURITY.md](docs/SECURITY.md) — security controls and legal compliance

## Requirements

* **Python 3.12+** (developed and tested on CPython **3.14**)
* PostgreSQL 16+
* Docker + Docker Compose (optional, recommended for the VPS)

## Quick start (local)

```bash
git clone https://github.com/micelo/HousingFinder.git
cd HousingFinder

python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt

cp .env.example .env              # then edit: bot token, chat id, database url
cp config.example.yaml config.yaml
```

Get your Telegram credentials:

1. Message [@BotFather](https://t.me/BotFather) → `/newbot` → copy the token
   into `TELEGRAM_BOT_TOKEN`.
2. Send your new bot any message.
3. `.venv/bin/python scripts/get_telegram_chat_id.py` → copy the id into
   `TELEGRAM_CHAT_ID`.

Create the schema and run one cycle:

```bash
.venv/bin/alembic upgrade head
.venv/bin/python -m app.main once      # single cycle, then exit
.venv/bin/python -m app.main run       # run continuously
```

## Configuration

Two files, with a strict split:

* **`.env`** — secrets only (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`,
  `DATABASE_URL`, `LOG_LEVEL`, `CONFIG_FILE`). Never committed.
* **`config.yaml`** — everything else. Safe to commit and review.

The defaults already encode the brief: max CHF 1200 total, 1–2 rooms plus
studios and shared rooms, 10 km radius / 35 min commute from EPFL, move-in
2026-09-01, desired move-out 2026-12-31, and the Lausanne-area towns. See
[`config.example.yaml`](config.example.yaml) for every option.

Two settings worth knowing:

* `search.min_match_score_to_notify` (default 50) — listings below this are
  stored but not sent, so you can lower it later without re-fetching.
* `search.accept_any_town_within_radius` (default true) — covers "other
  locations near EPFL" beyond the named towns.

## CLI

```bash
python -m app.main run           # daemon (default)
python -m app.main once          # one cycle, then exit
python -m app.main healthcheck   # exit 0 healthy / 1 unhealthy (used by Docker)
python -m app.main providers      # provider health table
```

## Telegram commands

`/status` · `/latest` · `/search` · `/providers` · `/pause` · `/resume` · `/help`

Every notification carries inline buttons: **Open listing**, **Applied**,
**Ignore** (never notify about it again), **Mute provider**. All commands and
buttons are restricted to your chat id.

## Deploying to a Linux VPS

### Option A — Docker Compose (recommended)

```bash
sudo mkdir -p /opt/housing-monitor && cd /opt/housing-monitor
sudo git clone https://github.com/micelo/HousingFinder.git .

sudo cp .env.example .env
sudo cp config.example.yaml config.yaml
sudo nano .env          # bot token, chat id, POSTGRES_PASSWORD
sudo chmod 600 .env     # credentials must not be world-readable
```

Set `DATABASE_URL` in `.env` to point at the compose service and add a
database password:

```
DATABASE_URL=postgresql+psycopg://housing:STRONG_PASSWORD@db:5432/housing
POSTGRES_PASSWORD=STRONG_PASSWORD
```

Then:

```bash
docker compose up -d --build     # migrations run automatically first
docker compose logs -f app
```

Start on boot via systemd:

```bash
sudo cp systemd/housing-monitor.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now housing-monitor
systemctl status housing-monitor
```

### Option B — native systemd, no Docker

```bash
sudo useradd --system --create-home --home-dir /opt/housing-monitor housing
cd /opt/housing-monitor
sudo -u housing git clone https://github.com/micelo/HousingFinder.git .
sudo -u housing python3 -m venv .venv
sudo -u housing .venv/bin/pip install -r requirements.txt

sudo -u postgres createuser housing --pwprompt
sudo -u postgres createdb housing --owner housing

sudo cp .env.example .env && sudo nano .env
sudo chown root:housing .env && sudo chmod 640 .env

sudo cp systemd/housing-monitor-native.service /etc/systemd/system/housing-monitor.service
sudo systemctl daemon-reload
sudo systemctl enable --now housing-monitor
sudo journalctl -u housing-monitor -f
```

The unit runs `alembic upgrade head` before each start, restarts on failure,
and starts after a reboot.

## Operations

```bash
docker compose logs -f app                     # follow logs (JSON, one line per event)
docker compose exec app python -m app.main healthcheck
docker compose exec app python -m app.main providers
docker compose restart app
```

Logs are structured JSON on stdout, collected by Docker (capped at 10 MB × 5
files) or journald. Every cycle emits `cycle.done` with counts of listings
found, new, updated, matching, notifications sent, and requests made.

If a provider's parser breaks, it is auto-disabled after
`disable_after_consecutive_failures` cycles and you get one Telegram alert
(not one per error). Re-enable it with the `/providers` command after fixing.

## Backup and restore

```bash
./scripts/backup.sh                    # -> ./backups/housing-<timestamp>.sql.gz
./scripts/backup.sh /mnt/backups       # custom directory
RETAIN_DAYS=30 ./scripts/backup.sh     # change retention (default 14 days)
```

Nightly backup via cron:

```cron
0 3 * * * cd /opt/housing-monitor && ./scripts/backup.sh >> /var/log/housing-backup.log 2>&1
```

Restore (this overwrites the database and stops the app while it runs):

```bash
./scripts/restore.sh backups/housing-20260721T030000Z.sql.gz
```

The only irreplaceable state is the database: it holds which listings you have
already been notified about. Losing it means re-notification of everything
currently live, not data corruption.

## Development

```bash
.venv/bin/python -m pytest -q            # 121 tests, no network access
.venv/bin/python -m pytest tests/test_matching.py -v
```

Tests never contact a real property site or Telegram: provider parsers run
against fixtures in `tests/fixtures/`, and HTTP is mocked with `respx`.

### Adding a provider

1. Subclass `BaseProvider` in `app/providers/`, implement `search()` returning
   `list[RawListing]`, and set `allowed_hosts`.
2. **First** check what the site actually permits and record it in
   `docs/PROVIDERS.md` — robots.txt, CAPTCHAs, ToS, whether an API or feed
   exists. Do not implement a provider that requires defeating a protection.
3. Register it in `PROVIDER_REGISTRY` (`app/providers/__init__.py`).
4. Add a fixture and parser tests.
5. Enable it in `config.yaml`.

Nothing else in the pipeline needs to change.

## Project layout

```
app/
  main.py            CLI entrypoint (run / once / healthcheck / providers)
  config.py          YAML + env configuration and search filters
  scheduler.py       APScheduler loop + database lock
  database.py        async engine and session scope
  http.py            rate limiting, SSRF guard, response caps
  logging.py         structured JSON logs with secret redaction
  models/            SQLAlchemy models (listing, notification, provider, …)
  providers/         base + flatfox + immobilier_ch
  services/          search, matching, deduplication, distance, notification
  repositories/      data access
  telegram/          client, formatter, commands
migrations/          Alembic
scripts/             chat-id helper, backup, restore
systemd/             Docker and native units
tests/               121 tests + fixtures
docs/                design, providers, security
```
