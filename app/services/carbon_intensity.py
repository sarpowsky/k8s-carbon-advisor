# app/services/carbon_intensity.py
"""Live grid intensity from Electricity Maps, with the yearly-average CSV as the floor.

The live reading is an *enhancement, never a dependency*: every failure path — no token,
bad token, un-entitled zone, quota, timeout, garbage payload — falls back to the caller's
yearly average and returns a normal 200. `/analyze` must never fail because someone else's
API is down.

This sits *over* `data_loader` rather than inside it: `DataStore` is a frozen dataclass of
DataFrames built once at boot, while this is per-request, async, stateful (it caches) and
fallible. Hence the plain-float `fallback` parameter on `get()` — this module knows nothing
about pandas, and `carbon_calculator` still just takes intensity as a number.

See docs/design-notes/electricity-maps.md for the full rationale.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

import httpx

from app.core.config import Settings

logger = logging.getLogger(__name__)

LATEST_PATH = "/carbon-intensity/latest"

# How long a failure is remembered. Without this, a dead upstream or an exhausted quota
# costs an outbound call (and a full timeout) on *every* request.
NEGATIVE_TTL_S = 300.0

Source = Literal["live", "live_stale", "yearly_average"]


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


@dataclass
class _ZoneState:
    """Per-zone cache slot. One lock per zone so a cold cache under load produces one
    upstream call rather than one per in-flight request."""

    lock: asyncio.Lock
    last_good: Intensity | None = None
    fresh_until: float = 0.0  # last_good counts as "live" before this
    retry_after: float = 0.0  # negative cache: don't call upstream before this


class IntensityProvider:
    """Caching client for the Electricity Maps "latest carbon intensity" endpoint.

    Constructed with `client=None` when no token is configured, which disables the live
    path entirely — no client, no network, no mocking needed in CI.
    """

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None,
        ttl_s: float,
        zones: frozenset[str] = frozenset(),
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._ttl_s = ttl_s
        # Optional allowlist. The free tier entitles exactly one zone, so without this we
        # spend a timeout-bounded round trip earning a 403 for every other region.
        self._zones = zones
        self._now = now  # injectable so TTL tests don't sleep
        self._states: dict[str, _ZoneState] = {}

    @property
    def enabled(self) -> bool:
        """True when a live lookup is even possible (i.e. a token was configured)."""
        return self._client is not None

    async def get(self, code: str, fallback: float) -> Intensity:
        """Live intensity for an ISO-3166-1 alpha-2 `code`, or `fallback` (the CSV yearly
        average) if the live path is disabled, throttled, or failing."""
        average = Intensity(gco2_per_kwh=fallback, source="yearly_average")
        if self._client is None:
            return average

        zone = code.upper()
        if self._zones and zone not in self._zones:
            return average

        state = self._states.get(zone)
        if state is None:
            state = self._states.setdefault(zone, _ZoneState(lock=asyncio.Lock()))

        fresh = self._fresh(state)
        if fresh is not None:
            return fresh

        async with state.lock:
            # Re-check: another coroutine may have refreshed while we waited on the lock.
            fresh = self._fresh(state)
            if fresh is not None:
                return fresh

            if self._now() < state.retry_after:
                return self._degraded(state, average)

            try:
                intensity = await self._fetch(zone)
            except Exception as exc:
                # Intentionally bare: the guarantee is that *nothing* in here reaches the
                # caller, so listing types would be a promise with holes in it (a malformed
                # base URL raises httpx.InvalidURL, outside HTTPError; a bug of ours raises
                # anything at all). The repr keeps the cause visible in logs either way, and
                # CancelledError is a BaseException, so real cancellation still propagates.
                # Logged once per negative-cache window, not once per request.
                logger.warning("live carbon intensity unavailable for zone %s: %r", zone, exc)
                state.retry_after = self._now() + NEGATIVE_TTL_S
                return self._degraded(state, average)

            state.last_good = intensity
            state.fresh_until = self._now() + self._ttl_s
            state.retry_after = 0.0
            return intensity

    def _fresh(self, state: _ZoneState) -> Intensity | None:
        """The cached reading if it's still within TTL, else None."""
        if state.last_good is not None and self._now() < state.fresh_until:
            return state.last_good
        return None

    def _degraded(self, state: _ZoneState, average: Intensity) -> Intensity:
        """Stale-if-error: a real reading from an hour ago beats a 2024 national average,
        so serve the last good value (flagged) and only drop to the CSV if we never had one."""
        if state.last_good is not None:
            return replace(state.last_good, source="live_stale")
        return average

    async def _fetch(self, zone: str) -> Intensity:
        """One upstream call. Raises on any transport, status, or payload problem —
        `get()` turns every one of those into a fallback."""
        assert self._client is not None  # guarded by the caller
        resp = await self._client.get(LATEST_PATH, params={"zone": zone})
        resp.raise_for_status()
        payload = resp.json()

        value = payload.get("carbonIntensity")
        # bool is an int subclass, and the API returns null when it has no data for a zone.
        if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
            raise ValueError(f"unusable carbonIntensity: {value!r}")

        updated_at = payload.get("updatedAt")
        is_estimated = payload.get("isEstimated")
        return Intensity(
            gco2_per_kwh=float(value),
            source="live",
            updated_at=updated_at if isinstance(updated_at, str) else None,
            is_estimated=is_estimated if isinstance(is_estimated, bool) else None,
        )

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()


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
        zones=zones,
    )
