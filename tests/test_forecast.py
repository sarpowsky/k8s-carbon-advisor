# tests/test_forecast.py
"""End-to-end /forecast tests through the TestClient (real startup data loaded).

The provider is stubbed, exactly as tests/test_analyze.py stubs it: this file is about the
route's contract — the 503 reasons, the 404/422 boundaries, and the shape of a real answer —
while the caching and upstream-failure behaviour is covered in tests/test_carbon_intensity.py.

Points are built relative to `datetime.now(UTC)` rather than pinned to a date, because the
route reads the wall clock to drop elapsed hours. Nothing here sleeps or touches the network.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.carbon_intensity import Forecast
from app.services.carbon_scheduler import ForecastPoint

UPDATED_AT = "2026-08-14T12:12:38.406Z"


def _points(values: list[float], *, offset_hours: int = 0) -> tuple[ForecastPoint, ...]:
    """Hourly points anchored to the current hour, so "now" is always values[0]."""
    top_of_hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    start = top_of_hour + timedelta(hours=offset_hours)
    return tuple(
        ForecastPoint(start=start + timedelta(hours=i), gco2_per_kwh=v)
        for i, v in enumerate(values)
    )


class _StubProvider:
    """Stands in for the Electricity Maps provider. `forecast=None` models every
    can't-answer path at once (no entitlement, quota, timeout, garbage payload), since the
    provider collapses all of them to None by design."""

    def __init__(self, forecast: Forecast | None, *, enabled: bool = True) -> None:
        self._forecast = forecast
        self.enabled = enabled
        self.calls = 0

    async def get_forecast(self, code: str) -> Forecast | None:
        self.calls += 1
        return self._forecast

    async def aclose(self) -> None:
        return None


@contextmanager
def _client(provider: _StubProvider) -> Iterator[TestClient]:
    """A running app with the live provider swapped out. The swap has to happen *after*
    startup, because the lifespan builds the real one."""
    app = create_app()
    with TestClient(app) as client:
        app.state.intensity = provider
        yield client


@pytest.fixture
def stub() -> _StubProvider:
    return _StubProvider(
        Forecast(
            zone="TR",
            points=_points([400.0, 390.0, 100.0, 380.0, 370.0, 360.0]),
            source="live",
            updated_at=UPDATED_AT,
        )
    )


# --- the happy path -----------------------------------------------------------------


def test_a_cleaner_window_later_is_reported_with_its_saving(stub: _StubProvider) -> None:
    with _client(stub) as client:
        resp = client.get("/forecast/TR", params={"duration_hours": 1})

    assert resp.status_code == 200
    body = resp.json()

    assert body["region"] == "TR"
    assert body["zone"] == "TR"
    assert body["duration_hours"] == 1
    assert body["horizon_hours"] == 6
    assert body["source"] == "live"
    assert body["updated_at"] == UPDATED_AT
    assert body["start_now"]["mean_gco2_per_kwh"] == pytest.approx(400.0)
    assert body["best"]["mean_gco2_per_kwh"] == pytest.approx(100.0)
    assert body["defer_hours"] == 2
    assert body["saving_pct"] == pytest.approx(75.0)
    assert "modelled, not measured" in body["note"]
    assert "embodied carbon" in body["note"]


def test_timestamps_are_utc_with_a_z_suffix(stub: _StubProvider) -> None:
    # An Istanbul audience reads these as UTC+3, so the label has to be unambiguous.
    with _client(stub) as client:
        body = client.get("/forecast/TR").json()

    for window in ("start_now", "best"):
        assert body[window]["start"].endswith("Z")
        assert body[window]["end"].endswith("Z")


def test_a_flat_grid_answers_run_now_with_no_saving() -> None:
    # The honest-answer case, and the one Turkey actually produces.
    provider = _StubProvider(
        Forecast(zone="TR", points=_points([350.0] * 5), source="live", updated_at=None)
    )

    with _client(provider) as client:
        body = client.get("/forecast/TR", params={"duration_hours": 2}).json()

    assert body["defer_hours"] == 0
    assert body["saving_pct"] == pytest.approx(0.0)
    assert body["start_now"] == body["best"]


def test_energy_kwh_prices_the_saving_in_kgco2(stub: _StubProvider) -> None:
    with _client(stub) as client:
        body = client.get("/forecast/TR", params={"duration_hours": 1, "energy_kwh": 10}).json()

    # 10 kWh at 400 g/kWh = 4.0 kg; at 100 g/kWh = 1.0 kg.
    assert body["start_now"]["kgco2"] == pytest.approx(4.0)
    assert body["best"]["kgco2"] == pytest.approx(1.0)
    assert body["kgco2_saved"] == pytest.approx(3.0)


def test_without_energy_kwh_no_kgco2_is_invented(stub: _StubProvider) -> None:
    with _client(stub) as client:
        body = client.get("/forecast/TR").json()

    assert body["kgco2_saved"] is None
    assert body["start_now"]["kgco2"] is None
    assert body["best"]["kgco2"] is None


def test_a_stale_forecast_is_labelled_in_the_body_not_just_the_status() -> None:
    provider = _StubProvider(
        Forecast(
            zone="TR",
            points=_points([400.0, 200.0]),
            source="live_stale",
            updated_at=UPDATED_AT,
        )
    )

    with _client(provider) as client:
        body = client.get("/forecast/TR").json()

    assert body["source"] == "live_stale"
    assert "may be out of date" in body["note"]


# --- the boundaries ------------------------------------------------------------------


def test_an_unknown_region_is_a_404_before_any_upstream_call(stub: _StubProvider) -> None:
    with _client(stub) as client:
        resp = client.get("/forecast/ZZ")

    assert resp.status_code == 404
    assert "unknown region" in resp.json()["detail"]
    assert stub.calls == 0  # the catalog check comes first; no quota spent on a typo


@pytest.mark.parametrize("duration", [0, -1, 25, 100])
def test_a_duration_outside_the_horizon_is_a_422(stub: _StubProvider, duration: int) -> None:
    with _client(stub) as client:
        resp = client.get("/forecast/TR", params={"duration_hours": duration})

    assert resp.status_code == 422


def test_a_non_positive_energy_is_a_422(stub: _StubProvider) -> None:
    with _client(stub) as client:
        assert client.get("/forecast/TR", params={"energy_kwh": 0}).status_code == 422


# --- unavailable, not degraded -------------------------------------------------------


def test_without_a_token_the_endpoint_503s_and_says_why() -> None:
    # conftest blanks the token, so this is the real provider in its real CI configuration —
    # and it is also the deployed pod's configuration today.
    app = create_app()
    with TestClient(app) as client:
        assert app.state.intensity.enabled is False
        resp = client.get("/forecast/TR")

    assert resp.status_code == 503
    detail = resp.json()["detail"]
    assert detail["reason"] == "live_forecast_disabled"
    assert "/analyze" in detail["message"]  # points at what still works


def test_an_unavailable_upstream_is_a_503_with_a_machine_readable_reason() -> None:
    with _client(_StubProvider(None)) as client:
        resp = client.get("/forecast/TR")

    assert resp.status_code == 503
    assert resp.json()["detail"]["reason"] == "upstream_unavailable"


def test_a_fully_elapsed_forecast_503s_rather_than_recommending_the_past() -> None:
    # The failure mode a cached forecast invites: every hour it describes is gone.
    provider = _StubProvider(
        Forecast(
            zone="TR",
            points=_points([100.0, 110.0], offset_hours=-6),
            source="live_stale",
            updated_at=UPDATED_AT,
        )
    )

    with _client(provider) as client:
        resp = client.get("/forecast/TR")

    assert resp.status_code == 503
    assert resp.json()["detail"]["reason"] == "horizon_too_short"


def test_a_horizon_too_short_for_the_requested_duration_is_a_503() -> None:
    provider = _StubProvider(
        Forecast(zone="TR", points=_points([300.0, 310.0]), source="live", updated_at=None)
    )

    with _client(provider) as client:
        resp = client.get("/forecast/TR", params={"duration_hours": 6})

    assert resp.status_code == 503
    detail = resp.json()["detail"]
    assert detail["reason"] == "horizon_too_short"
    assert "2 usable hour" in detail["message"]


def test_elapsed_hours_shrink_the_horizon_rather_than_the_answer() -> None:
    # Half the forecast is in the past; the reported horizon must be what's left, not what
    # was originally served.
    provider = _StubProvider(
        Forecast(
            zone="TR",
            points=_points([100.0, 100.0, 300.0, 200.0], offset_hours=-2),
            source="live_stale",
            updated_at=UPDATED_AT,
        )
    )

    with _client(provider) as client:
        body = client.get("/forecast/TR").json()

    assert body["horizon_hours"] == 2
    assert body["start_now"]["mean_gco2_per_kwh"] == pytest.approx(300.0)
    assert body["best"]["mean_gco2_per_kwh"] == pytest.approx(200.0)  # not the elapsed 100.0
