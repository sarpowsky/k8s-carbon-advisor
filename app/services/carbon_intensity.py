# app/services/carbon_intensity.py
"""Live grid data from Electricity Maps, with the yearly-average CSV as the floor.

Two upstream reads share one caching implementation:

* **`get()` — the latest reading.** An *enhancement, never a dependency*: every failure path
  — no token, bad token, un-entitled zone, quota, timeout, garbage payload — falls back to
  the caller's yearly average and returns a normal 200. `/analyze` must never fail because
  someone else's API is down.
* **`get_forecast()` — the next ~24 hours.** Added by feature/carbon-aware-scheduling. There
  is no offline forecast to fall back to, so this one returns `None` when it can't answer and
  `/forecast` turns that into a 503. `/analyze` is untouched by it.

Both go through `_cached()`, which owns the per-zone lock, the TTL, the negative cache and
stale-if-error. Sharing it is deliberate: a copy-pasted cache is how two paths quietly drift
into different failure semantics.

This sits *over* `data_loader` rather than inside it: `DataStore` is a frozen dataclass of
DataFrames built once at boot, while this is per-request, async, stateful (it caches) and
fallible. Hence the plain-float `fallback` parameter on `get()` — this module knows nothing
about pandas, and `carbon_calculator` still just takes intensity as a number.

See docs/design-notes/electricity-maps.md and docs/design-notes/carbon-aware-scheduling.md.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal

import httpx

from app.core.config import Settings
from app.services.carbon_scheduler import ForecastPoint

logger = logging.getLogger(__name__)

LATEST_PATH = "/carbon-intensity/latest"
FORECAST_PATH = "/carbon-intensity/forecast"

# How long a failure is remembered. Without this, a dead upstream or an exhausted quota
# costs an outbound call (and a full timeout) on *every* request.
#
# 900 s, not 300 s: 300 s was tuned when the live path only ever ran in one local process.
# In the deployed pod it can be 5 replicas (HPA max), each caching two endpoints (latest +
# forecast) in-process, so a sustained failure at 300 s is 12/h × 2 × 5 = 120 req/h — over
# the free tier's 50 req/h, and self-reinforcing because 429s are themselves negative-cached.
# 900 s makes the worst case 4/h × 2 × 5 = 40 req/h, inside the tier; a 15-minute retry is
# perfectly reasonable for a source that publishes hourly.
# See docs/design-notes/live-path-in-pod.md §5.
NEGATIVE_TTL_S = 900.0

Source = Literal["live", "live_stale", "yearly_average"]
# A forecast has no CSV floor, so it is only ever live or stale — never an average.
ForecastSource = Literal["live", "live_stale"]


@dataclass(frozen=True)
class Intensity:
    """A grid-intensity reading and — just as importantly — where it came from.

    `source` is echoed in the /analyze response: an estimate whose provenance is hidden is
    exactly the black box the rest of this app refuses to be.
    """

    gco2_per_kwh: float
    source: Source
    updated_at: str | None = None  # upstream `updatedAt`, live readings only
    is_estimated: bool | None = None  # upstream `isEstimated`: EM modelled it, not measured


@dataclass(frozen=True)
class Forecast:
    """Hourly intensity forecast for one zone, oldest point first.

    Unlike `Intensity` this carries no `is_estimated` flag, because the forecast entries
    don't have one — see §2 of the design note. Every forecast value is modelled by
    definition, and the route's `note` says so in words.
    """

    zone: str
    points: tuple[ForecastPoint, ...]
    source: ForecastSource
    updated_at: str | None = None  # upstream `updatedAt`


@dataclass
class _CacheSlot[T]:
    """Per-zone cache slot for one kind of upstream value. One lock per zone so a cold cache
    under load produces one upstream call rather than one per in-flight request."""

    lock: asyncio.Lock
    last_good: T | None = None
    fresh_until: float = 0.0  # last_good counts as "live" before this
    retry_after: float = 0.0  # negative cache: don't call upstream before this


class IntensityProvider:
    """Caching client for the Electricity Maps carbon-intensity endpoints.

    Constructed with `client=None` when no token is configured, which disables the live
    path entirely — no client, no network, no mocking needed in CI.
    """

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None,
        ttl_s: float,
        forecast_ttl_s: float | None = None,
        zones: frozenset[str] = frozenset(),
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._ttl_s = ttl_s
        # Tunable apart from the latest-reading TTL: they cache different things (a forecast
        # is republished hourly but describes a whole day) even though the defaults match.
        self._forecast_ttl_s = ttl_s if forecast_ttl_s is None else forecast_ttl_s
        # Optional allowlist. The free tier entitles exactly one zone, so without this we
        # spend a timeout-bounded round trip earning a 403 for every other region.
        self._zones = zones
        self._now = now  # injectable so TTL tests don't sleep
        self._states: dict[str, _CacheSlot[Intensity]] = {}
        self._forecasts: dict[str, _CacheSlot[Forecast]] = {}

    @property
    def enabled(self) -> bool:
        """True when a live lookup is even possible (i.e. a token was configured)."""
        return self._client is not None

    def _zone_for(self, code: str) -> str | None:
        """Normalized zone key, or None when the live path can't serve this region at all."""
        if self._client is None:
            return None
        zone = code.upper()
        if self._zones and zone not in self._zones:
            return None
        return zone

    async def get(self, code: str, fallback: float) -> Intensity:
        """Live intensity for an ISO-3166-1 alpha-2 `code`, or `fallback` (the CSV yearly
        average) if the live path is disabled, throttled, or failing."""
        average = Intensity(gco2_per_kwh=fallback, source="yearly_average")

        zone = self._zone_for(code)
        if zone is None:
            return average

        value, fresh = await self._cached(
            self._states, zone, self._fetch, self._ttl_s, "carbon intensity"
        )
        if value is None:
            return average
        if fresh:
            return value
        # Stale-if-error: a real reading from an hour ago beats a 2024 national average, so
        # serve the last good value — flagged, never silently.
        return replace(value, source="live_stale")

    async def get_forecast(self, code: str) -> Forecast | None:
        """Hourly forecast for `code`, or None when the live path is disabled, filtered by
        the zone allowlist, throttled, or failing.

        None rather than a fallback: there is no offline forecast to serve, and inventing a
        flat curve would be a recommendation dressed up as data.
        """
        zone = self._zone_for(code)
        if zone is None:
            return None

        value, fresh = await self._cached(
            self._forecasts, zone, self._fetch_forecast, self._forecast_ttl_s, "carbon forecast"
        )
        if value is None:
            return None
        if fresh:
            return value
        # A stale forecast is still useful — it describes hours that haven't happened yet.
        # Dropping the ones that *have* is the scheduler's job, since only it knows the wall
        # clock; the flag is what lets the response say the data is not fresh.
        return replace(value, source="live_stale")

    async def _cached[T](
        self,
        slots: dict[str, _CacheSlot[T]],
        zone: str,
        fetch: Callable[[str], Awaitable[T]],
        ttl_s: float,
        label: str,
    ) -> tuple[T | None, bool]:
        """The shared caching machinery: per-zone lock, TTL, negative cache, stale-if-error.

        Returns `(value, is_fresh)`. `value` is None only when we have never had a good one;
        `is_fresh` is False when it's the last good value served past its TTL. What to *do*
        with a stale or missing value differs per endpoint, so that decision stays with the
        caller and the mechanics stay here.
        """
        slot = slots.get(zone)
        if slot is None:
            slot = slots.setdefault(zone, _CacheSlot(lock=asyncio.Lock()))

        fresh = self._fresh(slot)
        if fresh is not None:
            return fresh, True

        async with slot.lock:
            # Re-check: another coroutine may have refreshed while we waited on the lock.
            fresh = self._fresh(slot)
            if fresh is not None:
                return fresh, True

            if self._now() < slot.retry_after:
                return slot.last_good, False

            try:
                value = await fetch(zone)
            except Exception as exc:
                # Intentionally bare: the guarantee is that *nothing* in here reaches the
                # caller, so listing types would be a promise with holes in it (a malformed
                # base URL raises httpx.InvalidURL, outside HTTPError; a bug of ours raises
                # anything at all). The repr keeps the cause visible in logs either way, and
                # CancelledError is a BaseException, so real cancellation still propagates.
                # Logged once per negative-cache window, not once per request.
                logger.warning("live %s unavailable for zone %s: %r", label, zone, exc)
                slot.retry_after = self._now() + NEGATIVE_TTL_S
                return slot.last_good, False

            slot.last_good = value
            slot.fresh_until = self._now() + ttl_s
            slot.retry_after = 0.0
            return value, True

    def _fresh[T](self, slot: _CacheSlot[T]) -> T | None:
        """The cached value if it's still within TTL, else None."""
        if slot.last_good is not None and self._now() < slot.fresh_until:
            return slot.last_good
        return None

    async def _fetch(self, zone: str) -> Intensity:
        """One upstream call. Raises on any transport, status, or payload problem —
        `get()` turns every one of those into a fallback."""
        assert self._client is not None  # guarded by the caller
        resp = await self._client.get(LATEST_PATH, params={"zone": zone})
        resp.raise_for_status()
        payload = resp.json()

        value = payload.get("carbonIntensity")
        if not _usable(value):
            raise ValueError(f"unusable carbonIntensity: {value!r}")

        updated_at = payload.get("updatedAt")
        is_estimated = payload.get("isEstimated")
        return Intensity(
            gco2_per_kwh=float(value),
            source="live",
            updated_at=updated_at if isinstance(updated_at, str) else None,
            is_estimated=is_estimated if isinstance(is_estimated, bool) else None,
        )

    async def _fetch_forecast(self, zone: str) -> Forecast:
        """One upstream forecast call. Raises on anything unusable, which `_cached()` turns
        into a negative-cache entry and `get_forecast()` into None."""
        assert self._client is not None  # guarded by the caller
        resp = await self._client.get(FORECAST_PATH, params={"zone": zone})
        resp.raise_for_status()
        payload = resp.json()

        points = _parse_points(payload.get("forecast"))
        if not points:
            raise ValueError("forecast contained no usable points")

        updated_at = payload.get("updatedAt")
        return Forecast(
            zone=zone,
            points=points,
            source="live",
            updated_at=updated_at if isinstance(updated_at, str) else None,
        )

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()


def _usable(value: object) -> bool:
    """A carbonIntensity we're willing to do arithmetic on.

    bool is an int subclass, and the API returns null when it has no data for a zone.
    """
    return not isinstance(value, bool) and isinstance(value, int | float) and value >= 0


def _parse_points(raw: object) -> tuple[ForecastPoint, ...]:
    """Wire entries → scheduler input, skipping anything unusable.

    Individual bad entries are dropped rather than failing the whole forecast: one malformed
    hour out of 25 shouldn't cost the other 24. An *entirely* unusable payload still raises,
    because the caller checks for emptiness.
    """
    if not isinstance(raw, list):
        raise ValueError(f"forecast is not a list: {type(raw).__name__}")

    points: list[ForecastPoint] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        value = entry.get("carbonIntensity")
        stamp = entry.get("datetime")
        if not _usable(value) or not isinstance(stamp, str):
            continue
        try:
            start = datetime.fromisoformat(stamp)
        except ValueError:
            continue
        # Upstream stamps everything with a trailing Z; be explicit rather than carrying a
        # naive datetime into arithmetic against an aware "now".
        if start.tzinfo is None:
            start = start.replace(tzinfo=UTC)
        points.append(ForecastPoint(start=start, gco2_per_kwh=float(value)))
    return tuple(points)


def from_settings(settings: Settings) -> IntensityProvider:
    """Build the provider for the running app. No token ⇒ live path disabled outright,
    which is the default and therefore what CI exercises."""
    token = settings.electricity_maps_token
    client = None
    if token:
        client = httpx.AsyncClient(
            base_url=settings.electricity_maps_base_url,
            headers={"auth-token": token},
            timeout=settings.electricity_maps_timeout_s,
        )
    zones = frozenset(
        z.strip().upper() for z in settings.electricity_maps_zones.split(",") if z.strip()
    )
    return IntensityProvider(
        client=client,
        ttl_s=settings.carbon_intensity_ttl_s,
        forecast_ttl_s=settings.forecast_ttl_s,
        zones=zones,
    )
