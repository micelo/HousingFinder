# Technical design

## Goal

A headless daemon that runs continuously on a Linux VPS, polls Swiss housing
providers for rentals near EPFL, filters them against configured criteria,
stores what it has seen, and pushes only genuinely new or meaningfully
changed matches to Telegram.

It is **not** a web application. There is no HTTP server; the only interfaces
are Telegram and a CLI.

## Component overview

```
                    ┌──────────────┐
                    │ APScheduler  │  every N minutes
                    └──────┬───────┘
                           ▼
                 ┌────────────────────┐
                 │  SchedulerLock     │  DB row; blocks other replicas
                 └─────────┬──────────┘
                           ▼
   ┌───────────────────────────────────────────────┐
   │              SearchService.run_cycle          │
   │                                               │
   │  providers run CONCURRENTLY, each isolated:   │
   │   ┌─────────┐  ┌──────────────┐               │
   │   │ Flatfox │  │ immobilier.ch│  …            │
   │   └────┬────┘  └──────┬───────┘               │
   │        └──────┬───────┘                       │
   │               ▼  list[RawListing]             │
   │        DistanceService   (coords → km, commute)│
   │        MatchingService   (mandatory + score)   │
   │        DeduplicationService (cross-provider)   │
   │        ListingRepository (insert / update)     │
   │        NotificationService (suppress dupes)    │
   └───────────────────────┬───────────────────────┘
                           ▼
                    ┌─────────────┐
                    │  Telegram   │
                    └─────────────┘
```

## Key design decisions

### Provider isolation is the central guarantee

Each provider runs inside `asyncio.wait_for` under a semaphore, and every
exception is converted into data (`ProviderRun.error`) rather than propagated.
A provider that times out, crashes, or returns 403 is recorded as unhealthy
and skipped; the others still complete and still notify. This is covered by
`test_one_broken_provider_does_not_stop_the_others` and
`test_provider_timeout_is_isolated`.

### Unknown is not the same as bad

The brief requires that a listing is never rejected merely because an
optional field is missing. `MatchingService.evaluate` therefore rejects only
on a **known** value that violates a mandatory rule. Missing values are
collected into `MatchResult.unknown_fields` and shown in the Telegram message
as an explicit "Unknown: …" line.

The one deliberate exception is location: a listing with neither a known town
nor coordinates is rejected, because otherwise a flat anywhere in Switzerland
would notify.

Note the interaction discovered during live testing: because unknown
`property_type` does not reject, non-residential rows (storage, offices) were
matching at 300–400 CHF. The fix belongs in the **provider**, not the matcher
— unclassifiable rows are now dropped at parse time so they never enter the
pipeline untyped.

### Incremental polling instead of full sweeps

Flatfox's feed is ~35 000 listings and ignores all filters. Rather than page
through it every ten minutes, the adapter stores the highest `pk` seen
(derived from `ListingRepository.max_provider_numeric_id`) and walks backwards
from the tail until it reaches that mark. Typical cost: 2–6 requests/cycle.

### Change detection via content hash

`RawListing.compute_content_hash()` hashes the fields whose change is worth a
message (title, total cost, base rent, rooms, availability dates, furnished,
address). A differing hash means "something material changed", and
`_classify_change` maps that to a notification type: price drop, availability
change, became available, or (via score comparison) partial→strong match.
Cosmetic edits produce no notification.

### Duplicate suppression is persistent, not in-memory

`notifications` has a unique index on
`(listing_id, notification_type, content_hash)`, and every send is recorded.
`already_sent()` is checked before sending. A restart, a re-deploy, or a
re-run of the same cycle therefore cannot resend. Failed sends are recorded
with `status='failed'`, which deliberately does **not** suppress a retry on
the next cycle — a Telegram outage must not lose a listing.

### Deduplication is conservative

Signals, cheapest first: canonical URL → same building (≤150 m) + rent +
rooms → identical normalized street + postcode + rent → similar title + rent
+ rooms.

Live data forced a correction here: listings with no street address
("auf Anfrage") and generic titles were merging across different towns. A
location-conflict guard now rejects any merge where postcodes or cities are
both known and disagree, and the title-similarity path additionally requires
a positively matching town.

Image perceptual hashing is **not** implemented: it would mean downloading
every photo every cycle, which is disproportionate load on the providers for
a marginal gain.

### No paid APIs

Coordinates come from the providers themselves. Where they are missing, a
built-in postcode/town table covering the EPFL area resolves them offline.
Nominatim geocoding and transport.opendata.ch routing are both optional and
**disabled by default**; when enabled, every result is cached in `geo_cache`
(including negatives) so the same address is never looked up twice. Without
routing, commute time is a documented heuristic
(`overhead + km × minutes_per_km`).

### Overlap prevention at two levels

`max_instances=1` + `coalesce=True` stops a single process from double-running
a cycle. The `scheduler_locks` row stops *other replicas*; it carries a
heartbeat so a long cycle is not judged abandoned, and a lock whose holder
died is taken over after `lock_stale_after_minutes`.

## Scheduler cycle, step by step

1. Check the pause flag (`app_state.scheduler_paused`, set via `/pause`).
2. Acquire the database lock, or skip the cycle.
3. Load enabled providers (config **and** runtime health both must allow it).
4. Load each provider's incremental cursor.
5. Run providers concurrently, bounded by `max_concurrent_providers`, each
   under `provider_timeout_seconds`.
6. Record per-provider health and a `search_cycles` row.
7. For every listing: resolve coordinates → distance → commute.
8. Apply mandatory filters, compute the 0–100 score.
9. Look for an existing record (same provider id) or a cross-provider duplicate.
10. Insert new, or update existing and classify the change.
11. Notify when matched, score ≥ threshold, and not already sent.
12. Write the cycle summary row.
13. Alert the administrator about persistently failing providers.
14. Release the lock (always, including on exception).

## Scoring

| Signal | Weight | Full marks at |
|---|---|---|
| Price | 30 | ≤ 50 % of budget, tapering to 0 at the cap |
| Availability duration | 25 | reaches `desired_move_out_date` (open-ended = 80 %) |
| Distance to EPFL | 20 | ≤ 2 km, tapering to 0 at `epfl_radius_km` |
| Commute | 10 | ≤ 15 min, tapering to 0 at `max_commute_minutes` |
| Known accommodation type | 5 | type resolved |
| Utilities included | 4 | true |
| Student-friendly | 3 | true |
| Virtual viewing | 3 | true |

Only listings scoring ≥ `min_match_score_to_notify` (default 50) are sent;
everything else is still stored, so nothing is lost and the threshold can be
lowered later without re-scraping.

## Reliability

| Failure | Behaviour |
|---|---|
| One provider raises | Isolated; recorded; others proceed |
| Provider hangs | `asyncio.wait_for` timeout, then isolated |
| Provider blocks us (403/429) | `BlockedRequestError`, provider stops immediately |
| Repeated provider failures | Auto-disabled after N, admin alerted once |
| PostgreSQL restarts | `pool_pre_ping` discards dead connections |
| PostgreSQL down | Cycle logs and returns; healthcheck exits 1; container restarts |
| Telegram down | Send recorded as failed, retried next cycle, listing kept |
| Process killed mid-cycle | Lock heartbeat goes stale; another run takes it over |
| VPS reboot | `restart: unless-stopped` / systemd `WantedBy=multi-user.target` |

## Testing strategy

121 tests, none of which touch a real property site or Telegram:

* provider parsers run against stored fixtures (`tests/fixtures/`), so a
  layout change surfaces as a failing test;
* the Flatfox API and the whole Telegram API are mocked with `respx`;
* repository, locking and full-cycle tests run against a real database
  (SQLite in tests, PostgreSQL in production) through the same SQLAlchemy code;
* the two guarantees the brief calls out explicitly — "one broken provider
  does not stop the others" and "duplicate notifications are not sent" — each
  have dedicated tests.
