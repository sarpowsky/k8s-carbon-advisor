# tests/test_carbon_intensity.py
"""Provider tests. The theme of nearly every case: whatever the upstream does, the caller
gets a usable number back — never an exception.

No network anywhere. `httpx.MockTransport` supplies the responses and a fake clock drives
the TTL, so nothing sleeps and CI needs no token. Async entry points run through
`asyncio.run()` rather than a pytest plugin, which keeps the dev pins untouched.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from app.core.config import Settings
from app.services import carbon_intensity as ci
from tests.payloads import REAL_V4_FORECAST_PAYLOAD

# Stands in for the CSV yearly average the route passes in.
AVERAGE = 400.0

LIVE_PAYLOAD = {
    "zone": "DE",
    "carbonIntensity": 123.0,
    "datetime": "2026-08-04T10:00:00.000Z",
    "updatedAt": "2026-08-04T10:05:00.000Z",
    "isEstimated": False,
}

# Recorded verbatim from api.electricitymaps.com/v4 on 2026-08-12. Kept byte-for-byte so the
# suite is pinned to a payload the API really sent, not to one we imagined it would.
REAL_V4_PAYLOAD = {
    "zone": "TR",
    "carbonIntensity": 353,
    "datetime": "2026-08-12T10:00:00.000Z",
    "updatedAt": "2026-08-12T10:04:49.265Z",
    "createdAt": "2026-08-11T22:37:17.158Z",
    "emissionFactorType": "lifecycle",
    "isEstimated": True,
    "estimationMethod": "TIME_SLICER_AVERAGE",
    "temporalGranularity": "hourly",
}


class _Clock:
    """Fake monotonic clock — TTL expiry is asserted by moving time, not by waiting."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class _Upstream:
    """Wraps a MockTransport handler and counts calls, so "did we actually hit the API?"
    is a real assertion rather than an inference."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.calls = 0
        self.requests: list[httpx.Request] = []
        self._handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        self.requests.append(request)
        return self._handler(request)


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=LIVE_PAYLOAD)


def _path_aware(request: httpx.Request) -> httpx.Response:
    """Answers both endpoints, so a test can prove the two caches are genuinely separate."""
    if request.url.path.endswith("/forecast"):
        return httpx.Response(200, json=REAL_V4_FORECAST_PAYLOAD)
    return httpx.Response(200, json=LIVE_PAYLOAD)


def _build(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    ttl_s: float = 1800.0,
    forecast_ttl_s: float | None = None,
    zones: frozenset[str] = frozenset(),
) -> tuple[ci.IntensityProvider, _Upstream, _Clock]:
    upstream = _Upstream(handler)
    clock = _Clock()
    client = httpx.AsyncClient(
        base_url="https://api.example.test/v4",
        headers={"auth-token": "test-token"},
        transport=httpx.MockTransport(upstream),
    )
    provider = ci.IntensityProvider(
        client=client,
        ttl_s=ttl_s,
        forecast_ttl_s=forecast_ttl_s,
        zones=zones,
        now=clock,
    )
    return provider, upstream, clock


# --- the live path ----------------------------------------------------------------


def test_live_reading_replaces_the_average() -> None:
    provider, upstream, _ = _build(_ok)

    result = asyncio.run(provider.get("DE", AVERAGE))

    assert result.gco2_per_kwh == pytest.approx(123.0)
    assert result.source == "live"
    assert result.updated_at == "2026-08-04T10:05:00.000Z"
    assert result.is_estimated is False

    # The request is shaped the way the API expects: versioned path, zone param, token header.
    assert upstream.calls == 1
    req = upstream.requests[0]
    assert req.url.path == "/v4/carbon-intensity/latest"
    assert req.url.params["zone"] == "DE"
    assert req.headers["auth-token"] == "test-token"


def test_a_real_recorded_v4_response_parses() -> None:
    # Guards the parsing against the actual API rather than our idea of it — including the
    # fields we don't consume (createdAt, emissionFactorType, temporalGranularity), which must
    # be ignored rather than tripping anything up.
    provider, _, _ = _build(lambda request: httpx.Response(200, json=REAL_V4_PAYLOAD))

    result = asyncio.run(provider.get("TR", AVERAGE))

    assert result.source == "live"
    assert result.gco2_per_kwh == pytest.approx(353.0)  # int in JSON, float to us
    assert result.updated_at == "2026-08-12T10:04:49.265Z"
    # TR is modelled by EM, not measured. Surfacing that is the point of the flag.
    assert result.is_estimated is True


def test_the_default_base_url_is_the_confirmed_v4_endpoint() -> None:
    # A regression guard on a value that was genuinely ambiguous until a token settled it.
    # Read off the field default, not a Settings() instance, so a developer's .env can't
    # turn this red.
    default = Settings.model_fields["electricity_maps_base_url"].default

    assert default == "https://api.electricitymaps.com/v4"


def test_lowercase_region_code_is_normalized_to_a_zone() -> None:
    provider, upstream, _ = _build(_ok)

    result = asyncio.run(provider.get("de", AVERAGE))

    assert result.source == "live"
    assert upstream.requests[0].url.params["zone"] == "DE"


# --- caching ----------------------------------------------------------------------


def test_second_call_inside_ttl_never_reaches_the_api() -> None:
    provider, upstream, clock = _build(_ok, ttl_s=1800.0)

    async def scenario() -> tuple[ci.Intensity, ci.Intensity]:
        first = await provider.get("DE", AVERAGE)
        clock.advance(1799.0)
        second = await provider.get("DE", AVERAGE)
        return first, second

    first, second = asyncio.run(scenario())

    assert first == second
    assert second.source == "live"
    assert upstream.calls == 1  # the whole point: 1 call, not 2


def test_call_after_ttl_expiry_refetches() -> None:
    provider, upstream, clock = _build(_ok, ttl_s=1800.0)

    async def scenario() -> ci.Intensity:
        await provider.get("DE", AVERAGE)
        clock.advance(1801.0)
        return await provider.get("DE", AVERAGE)

    result = asyncio.run(scenario())

    assert result.source == "live"
    assert upstream.calls == 2


def test_zones_are_cached_independently() -> None:
    provider, upstream, _ = _build(_ok)

    async def scenario() -> None:
        await provider.get("DE", AVERAGE)
        await provider.get("FR", AVERAGE)
        await provider.get("DE", AVERAGE)  # cached

    asyncio.run(scenario())

    assert upstream.calls == 2


def test_concurrent_cold_callers_make_a_single_request() -> None:
    # The thundering-herd guard: on a cold cache, N in-flight requests must not become N
    # upstream calls — that's how a 50/hour quota disappears in one burst.
    provider, upstream, _ = _build(_ok)

    async def scenario() -> list[ci.Intensity]:
        return list(await asyncio.gather(*(provider.get("DE", AVERAGE) for _ in range(10))))

    results = asyncio.run(scenario())

    assert upstream.calls == 1
    assert all(r.source == "live" and r.gco2_per_kwh == pytest.approx(123.0) for r in results)


# --- failure modes: every one degrades, none raises -------------------------------


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 503])
def test_http_error_status_falls_back_to_the_average(status: int) -> None:
    # 403 in particular is routine, not exceptional: the free tier entitles one zone.
    provider, _, _ = _build(lambda request: httpx.Response(status, json={"error": "nope"}))

    result = asyncio.run(provider.get("DE", AVERAGE))

    assert result.gco2_per_kwh == pytest.approx(AVERAGE)
    assert result.source == "yearly_average"
    assert result.updated_at is None


def test_timeout_falls_back_to_the_average() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    provider, _, _ = _build(timeout)

    result = asyncio.run(provider.get("DE", AVERAGE))

    assert result.source == "yearly_average"
    assert result.gco2_per_kwh == pytest.approx(AVERAGE)


def test_connect_error_falls_back_to_the_average() -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    provider, _, _ = _build(refused)

    assert asyncio.run(provider.get("DE", AVERAGE)).source == "yearly_average"


@pytest.mark.parametrize(
    "payload",
    [
        {},  # field absent
        {"carbonIntensity": None},  # API's "no data for this zone"
        {"carbonIntensity": "123"},  # string, not a number
        {"carbonIntensity": True},  # bool sneaking through int
        {"carbonIntensity": -5},  # not physical
    ],
    ids=["missing", "null", "string", "bool", "negative"],
)
def test_unusable_payload_falls_back_to_the_average(payload: dict) -> None:
    provider, _, _ = _build(lambda request: httpx.Response(200, json=payload))

    result = asyncio.run(provider.get("DE", AVERAGE))

    assert result.source == "yearly_average"
    assert result.gco2_per_kwh == pytest.approx(AVERAGE)


def test_an_unexpected_exception_still_degrades_rather_than_propagating() -> None:
    # The guarantee is absolute: nothing from in here reaches the caller, including
    # exception types we never anticipated (a bad base URL, or a bug of our own).
    def boom(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("something nobody predicted")

    provider, _, _ = _build(boom)

    result = asyncio.run(provider.get("DE", AVERAGE))

    assert result.source == "yearly_average"
    assert result.gco2_per_kwh == pytest.approx(AVERAGE)


def test_non_json_body_falls_back_to_the_average() -> None:
    provider, _, _ = _build(lambda request: httpx.Response(200, text="<html>gateway</html>"))

    assert asyncio.run(provider.get("DE", AVERAGE)).source == "yearly_average"


def test_optional_upstream_fields_may_be_absent() -> None:
    # Only carbonIntensity is load-bearing; the metadata is best-effort.
    provider, _, _ = _build(lambda request: httpx.Response(200, json={"carbonIntensity": 90}))

    result = asyncio.run(provider.get("DE", AVERAGE))

    assert result.source == "live"
    assert result.gco2_per_kwh == pytest.approx(90.0)
    assert result.updated_at is None
    assert result.is_estimated is None


# --- stale-if-error + negative caching --------------------------------------------


def test_stale_live_reading_beats_the_yearly_average() -> None:
    # A real reading from an hour ago is a better estimate than a 2024 national average.
    state = {"fail": False}

    def flaky(request: httpx.Request) -> httpx.Response:
        if state["fail"]:
            return httpx.Response(500)
        return httpx.Response(200, json=LIVE_PAYLOAD)

    provider, _, clock = _build(flaky, ttl_s=1800.0)

    async def scenario() -> ci.Intensity:
        await provider.get("DE", AVERAGE)  # warm the cache
        state["fail"] = True
        clock.advance(1801.0)  # expire it, forcing a refresh that will fail
        return await provider.get("DE", AVERAGE)

    result = asyncio.run(scenario())

    assert result.source == "live_stale"
    assert result.gco2_per_kwh == pytest.approx(123.0)  # the old live value, not 400.0


def test_failure_is_negative_cached_rather_than_retried_per_request() -> None:
    provider, upstream, clock = _build(lambda request: httpx.Response(500))

    async def scenario() -> None:
        for _ in range(5):
            result = await provider.get("DE", AVERAGE)
            assert result.source == "yearly_average"
        clock.advance(ci.NEGATIVE_TTL_S + 1.0)
        await provider.get("DE", AVERAGE)

    asyncio.run(scenario())

    # 5 rapid requests cost one upstream call; only the post-window one retries.
    assert upstream.calls == 2


# --- disabled / filtered paths -----------------------------------------------------


def test_zone_allowlist_short_circuits_before_any_request() -> None:
    provider, upstream, _ = _build(_ok, zones=frozenset({"DE"}))

    async def scenario() -> tuple[ci.Intensity, ci.Intensity]:
        return await provider.get("FR", AVERAGE), await provider.get("DE", AVERAGE)

    blocked, allowed = asyncio.run(scenario())

    assert blocked.source == "yearly_average"
    assert allowed.source == "live"
    assert upstream.calls == 1  # FR never left the process


def test_without_a_token_the_provider_is_disabled_and_builds_no_client() -> None:
    provider = ci.from_settings(Settings(electricity_maps_token=None))

    assert provider.enabled is False
    result = asyncio.run(provider.get("DE", AVERAGE))
    assert result.source == "yearly_average"
    assert result.gco2_per_kwh == pytest.approx(AVERAGE)
    asyncio.run(provider.aclose())  # a no-op, but must not blow up


def test_from_settings_wires_token_url_and_zone_allowlist() -> None:
    provider = ci.from_settings(
        Settings(
            electricity_maps_token="secret",
            electricity_maps_base_url="https://api.example.test/v9",
            electricity_maps_zones=" de , fr ,",  # sloppy input is normalized
            carbon_intensity_ttl_s=60.0,
            forecast_ttl_s=120.0,
        )
    )

    assert provider.enabled is True
    assert provider._zones == frozenset({"DE", "FR"})
    assert provider._client is not None
    assert provider._client.headers["auth-token"] == "secret"
    assert str(provider._client.base_url).startswith("https://api.example.test/v9")
    # The two TTLs are wired separately — a shared cache implementation, not a shared clock.
    assert provider._ttl_s == pytest.approx(60.0)
    assert provider._forecast_ttl_s == pytest.approx(120.0)
    asyncio.run(provider.aclose())


# --- the forecast path (feature/carbon-aware-scheduling) ---------------------------
#
# Same machinery as above, so these cases concentrate on what *differs*: there is no CSV
# floor, so the failure result is None rather than a fallback value.


def _forecast_ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=REAL_V4_FORECAST_PAYLOAD)


def test_a_real_recorded_forecast_response_parses() -> None:
    provider, upstream, _ = _build(_forecast_ok)

    result = asyncio.run(provider.get_forecast("TR"))

    assert result is not None
    assert result.source == "live"
    assert result.zone == "TR"
    assert result.updated_at == "2026-08-14T12:12:38.406Z"
    assert len(result.points) == 25
    # Wire form ("...T12:00:00.000Z", int) becomes aware-UTC datetimes and floats.
    assert result.points[0].start == datetime(2026, 8, 14, 12, 0, tzinfo=UTC)
    assert result.points[0].gco2_per_kwh == pytest.approx(331.0)
    assert result.points[-1].start == datetime(2026, 8, 15, 12, 0, tzinfo=UTC)

    req = upstream.requests[0]
    assert req.url.path == "/v4/carbon-intensity/forecast"
    assert req.url.params["zone"] == "TR"


def test_unusable_entries_are_skipped_rather_than_discarding_the_forecast() -> None:
    # One bad hour out of several shouldn't cost the good ones — but it must not silently
    # become a data point either.
    payload = {
        "zone": "TR",
        "forecast": [
            {"carbonIntensity": 300, "datetime": "2026-08-14T12:00:00.000Z"},
            {"carbonIntensity": None, "datetime": "2026-08-14T13:00:00.000Z"},  # no data
            {"carbonIntensity": "310", "datetime": "2026-08-14T14:00:00.000Z"},  # string
            {"carbonIntensity": True, "datetime": "2026-08-14T15:00:00.000Z"},  # bool as int
            {"carbonIntensity": -5, "datetime": "2026-08-14T16:00:00.000Z"},  # not physical
            {"carbonIntensity": 320},  # no timestamp
            {"carbonIntensity": 330, "datetime": "not-a-date"},
            {"carbonIntensity": 340, "datetime": "2026-08-14T19:00:00.000Z"},
            "not-an-entry",
        ],
    }
    provider, _, _ = _build(lambda request: httpx.Response(200, json=payload))

    result = asyncio.run(provider.get_forecast("TR"))

    assert result is not None
    assert [p.gco2_per_kwh for p in result.points] == [300.0, 340.0]


@pytest.mark.parametrize(
    "payload",
    [
        {},  # field absent
        {"forecast": None},
        {"forecast": []},
        {"forecast": "nope"},  # not a list
        {"forecast": [{"carbonIntensity": None}]},  # present but nothing usable
    ],
    ids=["missing", "null", "empty", "not-a-list", "all-unusable"],
)
def test_a_forecast_with_nothing_usable_is_unavailable(payload: dict) -> None:
    provider, _, _ = _build(lambda request: httpx.Response(200, json=payload))

    assert asyncio.run(provider.get_forecast("TR")) is None


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 503])
def test_forecast_http_errors_return_none_rather_than_raising(status: int) -> None:
    provider, _, _ = _build(lambda request: httpx.Response(status, json={"error": "nope"}))

    assert asyncio.run(provider.get_forecast("TR")) is None


def test_forecast_timeout_returns_none_rather_than_raising() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    provider, _, _ = _build(timeout)

    assert asyncio.run(provider.get_forecast("TR")) is None


def test_second_forecast_call_inside_ttl_never_reaches_the_api() -> None:
    provider, upstream, clock = _build(_forecast_ok, forecast_ttl_s=1800.0)

    async def scenario() -> None:
        await provider.get_forecast("TR")
        clock.advance(1799.0)
        await provider.get_forecast("TR")

    asyncio.run(scenario())

    assert upstream.calls == 1


def test_the_forecast_ttl_is_independent_of_the_latest_ttl() -> None:
    provider, upstream, clock = _build(_path_aware, ttl_s=60.0, forecast_ttl_s=1800.0)

    async def scenario() -> None:
        await provider.get("TR", AVERAGE)
        await provider.get_forecast("TR")
        clock.advance(61.0)  # past the latest TTL, well inside the forecast's
        await provider.get("TR", AVERAGE)  # refetches
        await provider.get_forecast("TR")  # still cached

    asyncio.run(scenario())

    assert upstream.calls == 3


def test_concurrent_cold_forecast_callers_make_a_single_request() -> None:
    provider, upstream, _ = _build(_forecast_ok)

    async def scenario() -> list[ci.Forecast | None]:
        return list(await asyncio.gather(*(provider.get_forecast("TR") for _ in range(10))))

    results = asyncio.run(scenario())

    assert upstream.calls == 1
    assert all(r is not None and len(r.points) == 25 for r in results)


def test_a_stale_forecast_is_served_flagged_rather_than_dropped() -> None:
    # Its early hours may have elapsed, but the rest still describes the future — so it's
    # worth serving, and worth labelling.
    state = {"fail": False}

    def flaky(request: httpx.Request) -> httpx.Response:
        if state["fail"]:
            return httpx.Response(500)
        return httpx.Response(200, json=REAL_V4_FORECAST_PAYLOAD)

    provider, _, clock = _build(flaky, forecast_ttl_s=1800.0)

    async def scenario() -> ci.Forecast | None:
        await provider.get_forecast("TR")
        state["fail"] = True
        clock.advance(1801.0)
        return await provider.get_forecast("TR")

    result = asyncio.run(scenario())

    assert result is not None
    assert result.source == "live_stale"
    assert len(result.points) == 25


def test_forecast_failure_is_negative_cached_rather_than_retried_per_request() -> None:
    provider, upstream, clock = _build(lambda request: httpx.Response(500))

    async def scenario() -> None:
        for _ in range(5):
            assert await provider.get_forecast("TR") is None
        clock.advance(ci.NEGATIVE_TTL_S + 1.0)
        await provider.get_forecast("TR")

    asyncio.run(scenario())

    assert upstream.calls == 2


def test_the_two_endpoints_have_separate_cache_slots() -> None:
    # A warm `latest` must not satisfy a forecast request (or vice versa) — they're different
    # values under the same zone key, and one generic slot type is what makes that easy to
    # get wrong.
    provider, upstream, _ = _build(_path_aware)

    async def scenario() -> tuple[ci.Intensity, ci.Forecast | None]:
        latest = await provider.get("TR", AVERAGE)
        forecast = await provider.get_forecast("TR")
        return latest, forecast

    latest, forecast = asyncio.run(scenario())

    assert latest.source == "live"
    assert forecast is not None and forecast.source == "live"
    assert upstream.calls == 2


def test_forecast_zone_allowlist_short_circuits_before_any_request() -> None:
    provider, upstream, _ = _build(_forecast_ok, zones=frozenset({"TR"}))

    async def scenario() -> tuple[ci.Forecast | None, ci.Forecast | None]:
        return await provider.get_forecast("FR"), await provider.get_forecast("tr")

    blocked, allowed = asyncio.run(scenario())

    assert blocked is None
    assert allowed is not None  # lowercase input, normalized to the allowed zone
    assert upstream.calls == 1


def test_without_a_token_the_forecast_path_is_disabled_and_makes_no_request() -> None:
    provider = ci.from_settings(Settings(electricity_maps_token=None))

    assert provider.enabled is False
    assert asyncio.run(provider.get_forecast("TR")) is None
    asyncio.run(provider.aclose())
