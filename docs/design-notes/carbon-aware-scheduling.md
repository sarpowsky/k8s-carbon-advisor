# Design Note — Carbon-Aware Scheduling (Electricity Maps forecast)

**Status:** signed off and **implemented** 2026-08-14 on `feature/carbon-aware-scheduling` · **Week 3,
follow-on (b)** · turns the advisor from *descriptive* ("you wasted 40 kWh") into *prescriptive* ("run
it at 18:00 and emit 2% less") — and is honest when the answer is "don't bother."

## 1. Goal, and the measurement that reframes it

[`next-steps.md`](../next-steps.md) parked this as *"defer this batch job to 03:00 when the grid is
clean."* **I checked that claim against the real Turkish grid before writing this note, and it does
not hold.** The live 24 h forecast for `TR`, refetched on implementation day (2026-08-14T12:12Z) and
recorded verbatim in [`tests/payloads.py`](../../tests/payloads.py):

| horizon | spread | cleanest hour | dirtiest hour |
|---|---|---|---|
| 25 hourly points | **324 – 383 gCO₂/kWh = 1.18×** | **18:00 UTC** | **03:00 UTC** |

Sliding-window savings vs. starting now, computed from that same payload:

| job duration | start now | best window | defer | saving |
|---|---|---|---|---|
| 1 h | 331.0 | 324.0 @ 18:00Z | 6 h | **2.1 %** |
| 3 h | 330.7 | 325.0 @ 16:00Z | 4 h | **1.7 %** |
| 6 h | 328.7 | 327.5 @ 13:00Z | 1 h | **0.4 %** |
| 12 h | 334.2 | *start now* | 0 h | **0.0 %** |

**03:00 is the worst hour on this grid, not the best.** Following the folk wisdom with a 1 h job
would emit **15.7% more** than simply starting now. The 2–5× intraday swing the Week-2 note cites is
real for hydro/wind-heavy grids; **TR is gas-dominated and nearly flat**, so shifting buys low single
digits, and past ~12 h of duration it buys exactly nothing. The free tier entitles one zone, so I
cannot demo a grid where this shines.

**This makes the feature more worth building, not less.** The check-in line stops being a marketing
claim and becomes a measurement: *"I built the carbon-aware scheduler, pointed it at the real Turkish
grid, and it says shifting saves 2% — and that deferring to 3am, which is the advice everyone repeats,
would make it 16% worse. The same code on a Nordic grid would find 2–3×."* That is the same instinct
as the `assumptions` block in `/analyze`: report what's true, including when it's unexciting.

Every number above is asserted in
[`tests/test_carbon_scheduler.py`](../../tests/test_carbon_scheduler.py) against the recorded payload,
so this section is executable rather than a claim in prose. It was also confirmed end-to-end through
the running app against the live API — `GET /forecast/TR?duration_hours=1` returned
`defer_hours: 6, saving_pct: 2.11`.

**Non-negotiable, inherited unchanged:** `/analyze` keeps its never-fail guarantee and its response
contract. Nothing in this note touches that path.

## 2. Endpoint + entitlement — verified, not assumed

| | |
|---|---|
| Request | `GET {base}/carbon-intensity/forecast?zone={ZONE}` |
| Auth / base | unchanged — `auth-token` header, `https://api.electricitymaps.com/v4` |
| Payload | `{zone, forecast[], updatedAt, temporalGranularity:"hourly"}` |
| Entry shape | `{"carbonIntensity": 359, "datetime": "2026-08-12T11:00:00.000Z"}` — **those two keys only** |
| Horizon | 25 hourly points ≈ now + 24 h |

Free-tier entitlement, checked with the local token (3 requests spent):

| endpoint | status | verdict |
|---|---|---|
| `carbon-intensity/forecast` | **200** | ✅ this feature is buildable |
| `carbon-intensity/history` | 200 | entitled, but a different feature → §9 |
| `power-breakdown/forecast` | 401 | not entitled → §9 |

Two consequences worth noting up front: forecast entries carry **no `isEstimated` flag** (the `latest`
endpoint does, and TR is `true` there — so the honest reading is that these are modelled too, and §6
says so in the note text); and **all datetimes are UTC `Z`**, which for an Istanbul audience is
UTC+3 — "16:00Z" is 19:00 local. The response labels the timezone explicitly rather than localising.

## 3. The seam

Mirrors the split the codebase already uses — a **pure function** for the math, a **fallible provider**
for the I/O — exactly as `carbon_calculator` sits beside `carbon_intensity`.

- **`app/services/carbon_scheduler.py`** (new, pure, no HTTP, no pandas): given hourly points and a
  duration, return the contiguous window with the lowest mean intensity, plus the baseline "start now"
  window. Sliding window, ~15 lines, trivially unit-testable — this is where the arithmetic in §1 lives.
- **`IntensityProvider.get_forecast(zone)`** (new method on the existing class): same lock / TTL /
  negative-cache / stale-if-error machinery that `get()` already proves. Its cache slot holds a
  forecast instead of a single reading.
  > **Decided: generalised.** `_ZoneState` became `_CacheSlot[T]`, and the lock / TTL / negative-cache
  > / stale-if-error flow moved into one generic `_cached()` returning `(value, is_fresh)` — the
  > caller decides what a stale or missing value *means*, since that genuinely differs between the two
  > endpoints. All 62 pre-existing tests passed untouched immediately after the refactor, which is the
  > evidence that the `latest` path's semantics are unchanged.
- **`GET /forecast/{region}`** (new route), optional `?duration_hours=` (default 1, 1–24) and
  `?energy_kwh=` (optional; converts % into kgCO₂ using the same `carbon_calculator` maths).
  A GET because it is a pure read — curl-able in one line for the demo, no request body.
  > Alternative considered: `POST /schedule` with a job body. Rejected for now — it invents a job
  > model we don't need, when the region + duration are the only inputs the answer depends on.

`region` is validated against the CSV catalog exactly as `/analyze` does, so an unknown code is still a
404 and the catalog stays the single source of valid keys.

## 4. Caching + quota

Same TTL (`1800 s`) and the same per-zone lock. Quota arithmetic, since this doubles the call sites:

| | per pod / h | × HPA max 5 |
|---|---|---|
| `latest` (existing) | ~2 | 10 |
| `forecast` (new) | ~2 | 10 |
| **total** | **~4** | **20 / 50** |

Still comfortably inside the free tier, which is the constraint that has shaped every choice here.

**Stale forecasts need one rule `latest` doesn't.** A stale reading is merely old; a stale *forecast*
can recommend an hour that has already passed. So: on serving a cached forecast, **drop points before
`now`**, and if nothing remains, treat it as unavailable rather than recommending the past.

## 5. Config

No new secret, no new dependency. Two additions to `Settings`, same `ADVISOR_` prefix:

| Setting | Default | Notes |
|---|---|---|
| `ADVISOR_FORECAST_TTL_S` | `1800` | Separate from `carbon_intensity_ttl_s` so the two can be tuned apart. |
| `ADVISOR_FORECAST_MAX_DURATION_H` | `24` | Upper bound on `duration_hours`; a window longer than the horizon can't be answered. |

Token, base URL, timeout and the zone allowlist are all reused as-is.

## 6. Error handling — the one genuine design question

**`/analyze` has a CSV floor. A forecast has none.** There is no offline yearly-average curve to fall
back to, so "never fail" is not available here; the choice is *how* to fail.

**My recommendation: `503` with a machine-readable reason**, for no-token, un-entitled zone, quota,
timeout, malformed payload, or an all-past stale forecast. Rationale: a forecast endpoint that returns
200 with `available: false` invites clients to ignore the flag and read a null best-window as "now is
optimal." A 503 is unambiguous, and this endpoint is genuinely unavailable without upstream data.
`/analyze` is untouched and still returns 200 in every one of those cases.

> **Decided: 503**, with the consequence accepted — **with no token, which is CI and which is the
> deployed pod by standing decision, `GET /forecast` always 503s.** The check-in run-sheet drives the
> *cluster* through `port-forward`, so this endpoint is demo-able **locally only**, exactly like the
> live intensity is today. It becomes a cluster demo the moment follow-on (a) lands. Three reasons
> ship in `detail.reason`: `live_forecast_disabled`, `upstream_unavailable`, `horizon_too_short`.

The `note` field carries the §2 caveat in words: values are modelled rather than measured, and times
are UTC.

## 7. Test plan

No test touches the network; `httpx.MockTransport` as established in `tests/test_carbon_intensity.py`.
The `conftest.py` token-blanking guarantee stays exactly as it is.

**`tests/test_carbon_scheduler.py`** (new, pure): flat curve ⇒ best window is "now", 0 % saving · known
dip ⇒ that window wins · duration > horizon ⇒ rejected · duration == horizon ⇒ one candidate ·
non-numeric / missing entries skipped · **the §1 TR numbers as a golden fixture**, so the note's
arithmetic is executable rather than a claim in prose.

**`tests/test_forecast.py`** (new, route): no token ⇒ 503 and *no client constructed* · happy path ⇒
best window + saving · unknown region ⇒ 404 (before any upstream call) · `duration_hours` out of range
⇒ 422 · 401/404/429/5xx/timeout/malformed ⇒ 503, never a traceback · second call inside TTL ⇒ transport
call count stays 1 · N concurrent cold callers ⇒ exactly 1 upstream request · cached forecast whose
points are all in the past ⇒ 503, not a recommendation to run yesterday.

**`tests/test_analyze.py`**: unchanged, and must stay green untouched — the proof this is additive.

**Where the build differed from this plan**, all three decided while writing the code:

1. **Payload parsing lives in the provider**, not the scheduler (`_parse_points`, next to the existing
   `latest` parsing). One module owns the wire format; the scheduler stays pure arithmetic over typed
   points. So "unusable entries skipped" is a `test_carbon_intensity.py` case, not a scheduler one.
   A malformed *hour* is dropped and the other 24 survive; a wholly unusable payload is a failure.
2. **Dropping elapsed points is the scheduler's job**, not the provider's. The provider's clock is
   `time.monotonic` (injectable, for TTL tests) and cannot be compared with a wall-clock timestamp;
   the scheduler takes `now` as a parameter and stays pure. The hour *containing* now is kept — it is
   the "start now" baseline, and dropping it would silently redefine "now" as the next hour.
3. **Added: windows never span a gap in the forecast.** Not in the original plan. Without it, a
   missing hour would be averaged over silently and a 6 h mean could rest on 3 h of data — the exact
   class of hidden assumption this project refuses elsewhere.

**Recorded payloads live in [`tests/payloads.py`](../../tests/payloads.py)** so the scheduler's golden
numbers and the provider's parsing are pinned to the *same* bytes the API really sent.

## 8. Out of scope → [`next-steps.md`](../next-steps.md)

`power-breakdown/forecast` (401, not entitled) · `carbon-intensity/history` and trend analysis (200 and
tempting, but a separate feature needing storage) · **actually mutating anything in the cluster** — this
advises, it does not create CronJobs or reschedule workloads; the app stays stateless and read-only ·
multi-zone comparison (free tier is one zone) · persisting forecasts · localising timestamps.

## 9. Build order — done

1. ✅ `carbon_scheduler.py` + its pure tests — the math, green (23 tests) before any I/O existed.
2. ✅ Generalised the cache slot; added `get_forecast()`; provider tests. The 62 pre-existing tests
   passed untouched, which is what makes the refactor safe to claim rather than hope.
3. ✅ `GET /forecast/{region}` route + schemas; 17 route tests.
4. ✅ README config table + endpoint docs, `next-steps.md` updates, and the §1 numbers refetched —
   the grid *had* moved, and the new payload makes the point more sharply (03:00 is now demonstrably
   the dirtiest hour, where on 08-12 it was merely not the cleanest).

**125 tests pass, `ruff check` and `ruff format --check` clean.** One PR on
`feature/carbon-aware-scheduling`, self-reviewed, **not merged without your OK**.

## Sources

- [Electricity Maps API reference](https://app.electricitymaps.com/developer-hub/api/reference) ·
  [free tier](https://www.electricitymaps.com/free-tier-api)
- Live `TR` forecast payload, fetched 2026-08-14T12:12Z and recorded verbatim in
  [`tests/payloads.py`](../../tests/payloads.py) — the source of every number in §1. The 2026-08-12
  payload that prompted this note showed the same shape (337–377, 1.12×, cleanest 17:00Z).
- Week 2 precedent: [`electricity-maps.md`](electricity-maps.md)
