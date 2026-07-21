# Security and legal compliance notes

## Legal position on data collection

This service polls publicly accessible listing data for **one person's own
housing search**. It is not a scraper-for-resale and it does not republish
anything.

Rules the code enforces, not merely documents:

| Rule | Where it is enforced |
|---|---|
| Never bypass a CAPTCHA | WGZimmer is excluded entirely — see `docs/PROVIDERS.md` |
| Never bypass anti-bot systems | Anibis excluded (serves a "Security check" page) |
| Stop when blocked | `HttpFetcher.get` raises `BlockedRequestError` on 401/403/429 |
| Respect robots.txt | Per-provider; disallowed paths/parameters are never requested |
| Never automate authenticated login | UNIL–EPFL portal excluded |
| Conservative rate limits | `RateLimiter`, per-provider `requests_per_minute` |
| Descriptive User-Agent | `user_agent` in config, sent on every request, contact URL included |
| Avoid unnecessary requests | Incremental cursor (Flatfox), `max_detail_pages` (immobilier.ch), `geo_cache` |
| Deterministic pacing, not random sleeps | Fixed minimum interval + bounded ≤0.25 s jitter |

If a provider asks you to stop, disable it in `config.yaml` (`enabled: false`)
or send `/providers` then use the **Mute** button on any notification.

**You remain responsible** for how you deploy this. Terms of Service change;
re-read them before enabling a new provider, and keep the polling interval
modest (the default of 10 minutes is already gentle).

## Secrets

* Credentials come only from environment variables / `.env`
  (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `DATABASE_URL`). They are never
  read from `config.yaml`, so the YAML is safe to commit and review.
* `.env` is in `.gitignore`. On the VPS it should be `chmod 600` and owned by
  root (the systemd unit reads it via `EnvironmentFile`).
* `alembic.ini` ships with an empty `sqlalchemy.url`; the real URL is injected
  at runtime by `migrations/env.py`.
* **Logs are scrubbed.** `app/logging.py` redacts any field whose key looks
  like a secret and rewrites `/bot<token>` inside URLs before output.
* The bot token in this repository's history should be treated as burned if it
  was ever committed — rotate it with `@BotFather` (`/revoke`) if in doubt.

## Input validation and injection

* Every provider result is validated by Pydantic (`RawListing`), which also
  clamps absurd values (rent > 100 000, rooms > 30, out-of-range coordinates)
  to `None` rather than trusting parser output.
* `canonical_url` must be `https://` or the model rejects it.
* All database access goes through SQLAlchemy Core/ORM with bound parameters;
  there is no string-interpolated SQL anywhere.
* **Telegram HTML injection is prevented** by escaping every interpolated
  value (`formatter.esc`) and validating URLs (`formatter.safe_url`) before
  they reach a message or an inline button. A listing titled
  `<b>pwn</b><a href='http://evil'>` renders as inert text — see
  `test_provider_supplied_html_is_escaped`.

## SSRF and request safety

`app/http.assert_url_allowed` runs before every outbound request and enforces:

1. scheme must be `https`;
2. host must be in that provider's explicit allowlist
   (`FlatfoxProvider.allowed_hosts` etc.);
3. the resolved address must be public — private, loopback, link-local and
   reserved ranges are refused, so a hijacked redirect or a poisoned DNS
   record cannot make the service talk to VPS-internal endpoints.

Additionally: connect and read timeouts on every request, redirects capped at
5, and a hard response-size cap (`max_response_bytes`, 8 MB default) so a
hostile or broken endpoint cannot exhaust memory.

## Telegram authorisation

* Administrative commands and inline buttons are restricted to
  `TELEGRAM_CHAT_ID` plus any `telegram.admin_chat_ids`. Everyone else gets
  "Not authorised." and no state change — see
  `test_non_admin_cannot_pause` and `test_non_admin_callback_is_refused`.
* The bot only ever sends to the configured chat id; it never replies to
  arbitrary chats with listing data.

## Container and host hardening

* Runs as non-root user `monitor` (uid 10001).
* `read_only: true` root filesystem, `tmpfs` for `/tmp`.
* `cap_drop: ALL` and `no-new-privileges:true`.
* PostgreSQL is not published to the host — only `expose`d on the compose
  network, so it is not reachable from the internet.
* `config.yaml` is mounted read-only.
* Dependencies are fully pinned in `requirements.txt` for reproducible builds.
* The native systemd unit adds `ProtectSystem=strict`, `PrivateTmp`,
  `NoNewPrivileges`, `RestrictNamespaces` and an address-family allowlist.

## What is deliberately not done

* No image downloading (so no perceptual hashing) — avoids large egress and
  needless load on providers.
* No headless browser in the default build — Playwright is a large attack
  surface and is only worth adding for a provider that genuinely requires it.
* No credential storage for any housing site — the service never logs in
  anywhere.
