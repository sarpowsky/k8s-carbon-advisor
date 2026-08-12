# Design Note — Real-Time Carbon Intensity (Electricity Maps)

**Status:** proposed, awaiting sign-off · **Week 2, item (a)** · replaces the yearly-average CSV
lookup with a live, cached grid-intensity call — *as an enhancement, never as a dependency*.

## 1. Goal & the one non-negotiable

Today `/analyze` multiplies wasted kWh by a **yearly national average** from
[`app/data/carbon_intensity.csv`](../../app/data/carbon_intensity.csv) (213 rows, OWID 2024). A grid's
real intensity swings by 2–5× within a single day, so the average is the least defensible number in
the whole chain. This swaps it for a live reading.

**Non-negotiable:** when there is no API token — which is the state in CI, in every fork, and on any
laptop without a key — the app must behave exactly as it does today, with zero outbound network. The
live path is strictly additive. CI must stay green without ever holding the secret.

## 2. Endpoint + auth

| | |
|---|---|
| Request | `GET {base}/carbon-intensity/latest?zone={ZONE}` |
| Base (default) | `https://api.electricitymaps.com/v4` |
| Auth | header `auth-token: <token>` |
| Field we consume | `carbonIntensity` — gCO₂eq/kWh, **same unit as our CSV**, so no conversion |
| Also returned | `zone`, `datetime`, `updatedAt`, `isEstimated`, `estimationMethod` |
| Free tier | **1 zone**, **50 requests/hour** |

> **Resolved 2026-08-12 — it is v4.** Written as an open item: the docs are self-inconsistent, with the
> developer hub documenting `/v4/…` on `api.electricitymaps.com` while getting-started, the published
> examples and every third-party integration use `/v3/…` on `api.electricitymap.org` (note: singular
> *map* in the v3 host). Unconfirmable without a key, so the base URL was made a config value (§5).
> With a token issued, `GET https://api.electricitymaps.com/v4/carbon-intensity/latest?zone=TR`
> returned 200 and the default is now pinned there. Verified payload:
>
> ```json
> {"zone":"TR","carbonIntensity":353,"datetime":"2026-08-12T10:00:00.000Z",
>  "updatedAt":"2026-08-12T10:04:49.265Z","emissionFactorType":"lifecycle",
>  "isEstimated":true,"estimationMethod":"TIME_SLICER_AVERAGE","temporalGranularity":"hourly"}
> ```
>
> All three fields we consume — `carbonIntensity`, `updatedAt`, `isEstimated` — are present and
> correctly typed, so the parsing in `_fetch` needed no change. Note `isEstimated: true` for TR: EM
> models this zone rather than measuring it, which is exactly why the flag is echoed to the client.

The **1-zone free tier** is the constraint that shapes everything below: we can serve ~213 regions
from the CSV but at most one of them live. A 403 for an un-entitled zone is therefore a *routine,
expected* response, not an error — §6 treats it as such.

## 3. The seam

`carbon_calculator` already takes intensity as a plain parameter, so it is untouched. The entire
change lands on the single line that *produces* that parameter —
[`analyze.py:44`](../../app/api/routes/analyze.py#L44), `store.region_intensity(req.region)`.

**Proposal:** a new `app/services/carbon_intensity.py` holding an `IntensityProvider` with one method,
`async get(code) -> Intensity`, where `Intensity` carries `gco2_per_kwh`, `source`, and the live
metadata when present. The provider tries the API, then falls back to `store.region_intensity()`. It
is built once in the lifespan alongside the DataStore and hangs off `app.state`.

> **Small deviation from the brief, flagged for your call.** You framed this as "swap the CSV lookup
> *inside* `data_loader`". I'd keep the HTTP out of there. `DataStore` is a **frozen dataclass of
> DataFrames built once at boot**; a live call is per-request, async, stateful (it needs a cache), and
> fallible. Putting those in the same object makes it un-freezable, forces every existing pandas test
> to also reason about HTTP, and blurs boot-time I/O with request-time I/O. Composing a thin provider
> *over* the DataStore is the same swap at the same seam, with `data_loader` left as the pure CSV
> layer it already is. Say the word and I'll do it literally instead.

`GET /regions` keeps reading the CSV unchanged — it is the static *catalog* of valid region keys, not
a live reading, and listing it must not fan out 213 API calls.

**Zone mapping:** pass our ISO-3166-1 alpha-2 code straight through as the zone key. It's correct for
most countries; sub-national zones (`US-CAL-CISO`) and uncovered countries simply 404/403 and fall
back. A real `/zones`-driven mapping is out of scope (§8).

## 4. Caching / TTL

The data refreshes **hourly** and the free tier allows **50 req/h**, so per-request calls are both
wasteful and quota-suicide.

- **In-process TTL cache**, keyed by zone: a plain dict of `(value, fetched_at)` on the provider.
  Default TTL **1800 s** — half the upstream refresh interval, and it caps one pod at ~2 req/h/zone.
  With the HPA's max of 5 pods that's ~10 req/h worst case, comfortably inside 50.
- **No shared cache.** Per-pod state keeps pods stateless and independent, exactly as Week 1
  established. Redis for a shared cache is a Week-3+ conversation (§8).
- **`asyncio.Lock` per zone** so N concurrent requests arriving on a cold/expired entry produce **one**
  upstream call, not N. Cheap, and it's the difference between 2 req/h and a quota burn under load.
- **Negative caching, 300 s.** A failure caches *as a failure* — otherwise a dead API or an exhausted
  quota means an outbound call (and a 3 s timeout) on every single request.
- **Stale-if-error.** If a refresh fails but we hold a previous good value, serve that (marked stale)
  rather than dropping to the yearly average. A 90-minute-old real reading beats a 2024 average.

## 5. Config surface

All `ADVISOR_`-prefixed on `Settings`, per the existing pattern:

| Setting | Default | Notes |
|---|---|---|
| `ADVISOR_ELECTRICITY_MAPS_TOKEN` | `None` | **Secret.** Absent ⇒ live path fully disabled. K8s Secret → env; `.env` is already gitignored. Never logged, never echoed in a response. |
| `ADVISOR_ELECTRICITY_MAPS_BASE_URL` | `https://api.electricitymaps.com/v4` | Version escape hatch (§2). |
| `ADVISOR_CARBON_INTENSITY_TTL_S` | `1800` | |
| `ADVISOR_ELECTRICITY_MAPS_TIMEOUT_S` | `3.0` | Hard cap; no in-request retries — the CSV fallback *is* the retry path. |
| `ADVISOR_ELECTRICITY_MAPS_ZONES` | `""` | Optional comma-separated allowlist. Empty ⇒ try any zone. Set it to your one entitled free-tier zone to stop burning quota on guaranteed 403s. |

**Dependency change:** `httpx==0.28.1` moves from `[dev]` into runtime `dependencies` (it's currently
dev-only, for `TestClient`). Same pin, so no version churn — but it does enter the image. No new
third-party dep is introduced.

## 6. Error handling

**The upstream can never fail an `/analyze` request.** Every one of these falls back to the CSV value
and returns 200:

no token · 401/403 (bad key, or zone outside the free tier — *expected*) · 404 (unknown zone) ·
429 (quota) · 5xx · connect/read timeout · malformed JSON or missing/non-numeric `carbonIntensity`.

Logged at WARNING with zone + reason, **once per negative-cache window** rather than per request — the
negative cache gives us that de-duplication for free. Token never appears in a log line.

**Response contract change**, worth your explicit OK: `CarbonOut` gains
`source: "live" | "live_stale" | "yearly_average"` plus optional `intensity_updated_at` /
`is_estimated`, and the hard-coded `CARBON_NOTE` — which today asserts *"Grid intensity is a yearly
national average, not real-time"* — becomes conditional on the source. Leaving that sentence in place
while serving a live number would make the API lie about its own provenance. Additive fields only; no
existing field changes type or disappears.

## 7. Test plan

No test touches the network. `httpx.MockTransport` drives the fake responses — no `respx`, no new dep.

**`tests/test_carbon_intensity.py`** (new): token absent ⇒ CSV value, and *no HTTP client is even
constructed* · happy path ⇒ live value + `source="live"` · second call inside TTL ⇒ **transport call
count stays 1** · call after TTL expiry ⇒ refetch · each of 401/403/404/429/5xx/timeout ⇒ CSV, 200 ·
malformed payload ⇒ CSV · refresh failure with a prior good value ⇒ `live_stale` · N concurrent cold
callers ⇒ exactly 1 upstream request (the lock) · allowlist blocks a non-listed zone before any call.

**`tests/test_analyze.py`** (extend): default (no token) ⇒ `carbon.source == "yearly_average"` and the
existing golden numbers are **unchanged** · provider stubbed live ⇒ number tracks the live intensity
and the note drops the "yearly average" claim.

Every existing test passes untouched, since no-token is the default. Live verification against the
real API is a documented manual `curl` + one `make` target, run once by hand when the key lands —
never in CI.

## 8. Out of scope → [`docs/next-steps.md`](../next-steps.md)

`/zones`-driven zone mapping (sub-national US/CA zones; GCP region → zone via the API's
`dataCenterProvider` / `dataCenterRegion` params — the natural follow-on, since we *are* a GKE
workload) · forecast endpoints and carbon-aware scheduling ("run this batch job at 03:00 when the grid
is clean") · shared/distributed cache across pods · historical time-series and `power-breakdown` ·
Prometheus counters for cache-hit and fallback rates · persisting live readings for trend analysis ·
`emissionFactorType=direct` and the other query knobs.

## 9. Build order (on sign-off)

1. `Settings` fields + `httpx` to runtime deps.
2. `carbon_intensity.py`: `Intensity`, `IntensityProvider`, cache, fallback.
3. Wire into the lifespan + `analyze.py`; extend `CarbonOut`.
4. Tests (§7), then README config + `next-steps.md` entries.

One PR on `feature/electricity-maps`, self-reviewed, CI green, **not merged without your OK**.

## Sources

- [Electricity Maps developer hub](https://app.electricitymaps.com/developer-hub/api/reference) ·
  [getting started](https://app.electricitymaps.com/developer-hub/api/getting-started) ·
  [free tier](https://www.electricitymaps.com/free-tier-api)
