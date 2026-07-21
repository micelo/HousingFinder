# Provider feasibility assessment

Every provider named in the brief was investigated directly (robots.txt
fetched, endpoints probed, pages rendered) in **July 2026**. Nothing below is
inferred: each verdict states what was actually observed.

Access categories are kept distinct, as required:

| Code | Meaning |
|---|---|
| **A** | Official public API (documented, no key) |
| **B** | Partner / affiliate API (contract required) |
| **C** | RSS / XML / JSON feed |
| **D** | Structured data in public pages (schema.org / JSON-LD) |
| **E** | Internal website endpoint (undocumented XHR used by the site's own SPA) |
| **F** | Permitted HTML scraping |
| **✗** | Not permitted or not technically possible |

## Summary

| Provider | Category | Status | Evidence |
|---|---|---|---|
| **Flatfox** | **A** | ✅ **implemented** | `GET https://flatfox.ch/api/v1/public-listing/` returns HTTP 200 JSON, no auth. robots.txt allows all but `/admin/`, `/cockpit/`, `/partner/`. Endpoint confirmed as the one the site's own frontend calls (found in `main.*.js`). |
| **immobilier.ch** | **D** | ✅ **implemented** | Detail pages are server-rendered and embed schema.org `RealEstateListing` JSON-LD (price, rooms, geo, `availabilityStarts`). Sitemap advertised by robots.txt itself: `Sitemap: https://www.immobilier.ch/fr/sitemap` → `/sitemap/rents.xml` (18 883 URLs). |
| WGZimmer | ✗ | ❌ excluded | robots.txt permits everything but `/scam/`, **but** search is POST-only and the form carries a `g-recaptcha-response` field. A plain GET returns the form with no results. Automating it would mean defeating a CAPTCHA. |
| Homegate | ✗ | ❌ excluded | Returns **HTTP 403** to non-browser clients. robots.txt additionally disallows most query-parameter search URLs. Blocked ⇒ we stop, per the scraping rules. |
| ImmoScout24 CH | ✗ | ⏸ deferred | SPA-rendered; no public API. Same operator (Swiss Marketplace Group) and anti-bot posture as Homegate. Only an **E**-category internal endpoint would work, which is out of scope for the initial version. |
| Anibis | ✗ | ❌ excluded | `https://www.anibis.ch/robots.txt` does not return robots.txt at all — it serves an HTML **"Security check"** anti-bot interstitial. Bypassing it is explicitly forbidden. |
| Comparis Immobilien | ✗ | ⏸ deferred | Aggregator that republishes the other portals, so it mostly adds duplicates. robots.txt disallows `*/searchsubscription/`, `*/immobilien/pricedevelopment/*` and other search surfaces. |
| Newhome | ⏸ | ⏸ deferred | robots.txt is permissive for search paths and a sitemap exists, **but** results are client-rendered: the HTML contains no listings, no JSON-LD, no `__NEXT_DATA__`. Would require Playwright. |
| WG-Gesucht | ✗ | ❌ excluded | robots.txt is effectively empty (1 byte) so permission is ambiguous, and the site is German-market focused with known anti-bot measures. Not worth the legal ambiguity for EPFL coverage. |
| UNIL–EPFL Housing Portal | ✗ | ❌ excluded | `logement.unil.ch` does not resolve publicly; the student housing portal sits behind AAI/SWITCH authentication. Automating an authenticated login is not permitted. |
| FMEL | ✗ | ❌ excluded | robots.txt is permissive (`Crawl-delay: 10`), but FMEL publishes **no per-listing feed**: it operates a waiting-list application system (`/nos-maisons` describes buildings, not vacancies). Nothing to poll. |
| coloc.ch | ✗ | ❌ excluded | Domain serves a parked placeholder page (3.8 KB, no listings). The service is defunct. |

## Implemented provider details

### Flatfox — public JSON API (category A)

`GET https://flatfox.ch/api/v1/public-listing/?limit=&offset=`

Verified behaviour that shapes the adapter:

* **All filter parameters are ignored.** `query`, `north/south/east/west`,
  `max_price`, `object_category`, `ordering` and every other candidate were
  tested individually: `count` stayed identical (35 383) in each case. The
  endpoint is an unfiltered feed, so **filtering happens on our side**.
* **Results are ordered by `pk` ascending**, so the newest listings are at
  the tail. The adapter therefore seeks to `offset = count - PAGE_SIZE` and
  walks *backwards* until it reaches the highest `pk` already stored.
  A cycle costs ~2–6 requests instead of ~354 full-feed pages.
* Rich fields: `rent_net`, `rent_charges`, `rent_gross`, `number_of_rooms`,
  `latitude`/`longitude`, `is_furnished`, `moving_date` (+`moving_date_type`),
  `object_category`/`object_type`, images, agency.
* `moving_date` is only a real date when `moving_date_type == "dat"`;
  `"imm"` means immediately and `"agr"` means by agreement.
* Only categories `APARTMENT`, `HOUSE`, `SHARED` are residential. Live data
  showed `INDUSTRY` (offices, storage rooms, shops) and `PARK` rows priced
  at 300–400 CHF, which an earlier blocklist let through and which then
  scored as attractive "housing". The adapter now uses an **allowlist** of
  categories *and* requires a mapped `object_type`.
* Detail endpoint: `GET /api/v1/public-listing/{pk}/`.

### immobilier.ch — structured data in public pages (category D)

Two-step: read `https://www.immobilier.ch/sitemap/rents.xml`, keep detail
URLs (they end in a 5+ digit id) whose slug matches a configured town and is
not commercial, then fetch each page and parse its `RealEstateListing`
JSON-LD.

Compliance notes:

* robots.txt disallows `/sign-in`, `/*/favoris`, `/*/carte/` (map views),
  error pages, and the `clrs`, `gr`, `v=m`, `radius` parameters. The adapter
  touches none of these — only the sitemap and detail pages.
* The **search results page is intentionally not used**: it is client-rendered,
  so it would require a headless browser while providing less data than the
  detail page already gives.
* Rate limited to 10 requests/minute and capped at `max_detail_pages` (25)
  detail fetches per cycle.
* Charges are not a JSON-LD field; they appear only in the listing name as
  `(+ 210.- charges)` and are parsed from there.
* The rents sitemap is ~16 MB, which exceeds the global 8 MB response cap, so
  this provider carries an explicit larger `max_response_bytes` (still bounded).

## Adding the deferred providers later

`newhome.ch` and `immoscout24.ch` both need JavaScript rendering. If they are
added, keep Playwright confined to that provider module, keep the existing
rate limits, and add HTML fixtures to `tests/` exactly as the two implemented
providers do — the pipeline itself needs no changes, only a new class in
`app/providers/` registered in `PROVIDER_REGISTRY`.
