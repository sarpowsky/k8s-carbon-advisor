# tests/test_carbon_scheduler.py
"""Scheduler tests — pure arithmetic, no network, no clock (`now` is passed in).

The recurring theme: the recommendation must be *honest*. It never proposes waiting for a
saving that isn't there, never averages over hours the forecast didn't cover, and never
recommends an hour that has already gone.

The last block pins the note's §1 numbers to the recorded TR payload, so the design note's
arithmetic is executable rather than a claim in prose.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.services import carbon_scheduler as cs
from tests.payloads import REAL_TR_NOW, real_tr_points

NOW = datetime(2026, 8, 14, 12, 0, tzinfo=UTC)


def _points(values: list[float], *, start: datetime = NOW) -> list[cs.ForecastPoint]:
    """Hourly points from `start`, one per value."""
    return [
        cs.ForecastPoint(start=start + timedelta(hours=i), gco2_per_kwh=v)
        for i, v in enumerate(values)
    ]


# --- the basic shape of an answer ---------------------------------------------------


def test_a_dip_later_in_the_horizon_wins() -> None:
    result = cs.plan(_points([400.0, 400.0, 100.0, 400.0]), 1, NOW)

    assert result is not None
    assert result.best.start == NOW + timedelta(hours=2)
    assert result.best.mean_gco2_per_kwh == pytest.approx(100.0)
    assert result.defer_hours == 2
    assert result.saving_pct == pytest.approx(75.0)


def test_a_flat_grid_recommends_now_and_admits_zero_saving() -> None:
    # The common case for Turkey, and the one a scheduler is most tempted to lie about.
    result = cs.plan(_points([350.0] * 6), 2, NOW)

    assert result is not None
    assert result.best == result.start_now
    assert result.best.start == NOW
    assert result.defer_hours == 0
    assert result.saving_pct == pytest.approx(0.0)


def test_ties_go_to_the_earliest_window() -> None:
    # The minimum appears twice; recommending the later one would mean waiting for nothing.
    result = cs.plan(_points([300.0, 400.0, 300.0]), 1, NOW)

    assert result is not None
    assert result.best.start == NOW
    assert result.defer_hours == 0


def test_starting_now_is_kept_as_the_baseline_even_when_it_is_the_dirtiest_hour() -> None:
    result = cs.plan(_points([500.0, 100.0]), 1, NOW)

    assert result is not None
    assert result.start_now.start == NOW
    assert result.start_now.mean_gco2_per_kwh == pytest.approx(500.0)


def test_a_window_reports_its_mean_and_its_span() -> None:
    result = cs.plan(_points([300.0, 400.0, 500.0]), 3, NOW)

    assert result is not None
    assert result.start_now.start == NOW
    assert result.start_now.end == NOW + timedelta(hours=3)  # end is exclusive
    assert result.start_now.mean_gco2_per_kwh == pytest.approx(400.0)


# --- refusing to answer, rather than guessing ---------------------------------------


def test_duration_longer_than_the_horizon_is_rejected() -> None:
    assert cs.plan(_points([300.0, 310.0, 320.0]), 4, NOW) is None


def test_duration_equal_to_the_horizon_leaves_exactly_one_candidate() -> None:
    result = cs.plan(_points([300.0, 500.0]), 2, NOW)

    assert result is not None
    assert result.best == result.start_now
    assert result.saving_pct == pytest.approx(0.0)


@pytest.mark.parametrize("duration", [0, -1])
def test_a_non_positive_duration_is_rejected(duration: int) -> None:
    assert cs.plan(_points([300.0] * 5), duration, NOW) is None


def test_an_empty_forecast_is_rejected() -> None:
    assert cs.plan([], 1, NOW) is None


def test_zero_intensity_does_not_divide_by_zero() -> None:
    # Physically implausible, but a null-ish upstream shouldn't crash the endpoint.
    result = cs.plan(_points([0.0, 0.0]), 1, NOW)

    assert result is not None
    assert result.saving_pct == pytest.approx(0.0)


# --- the past is never recommended --------------------------------------------------


def test_elapsed_hours_are_dropped_before_anything_is_compared() -> None:
    # A cached forecast outlives its early hours. The cleanest hour here is in the past, and
    # recommending it would mean advising a run that already didn't happen.
    points = _points([100.0, 400.0, 390.0], start=NOW - timedelta(hours=1))

    result = cs.plan(points, 1, NOW)

    assert result is not None
    # The 100.0 hour is by far the cleanest and is also gone; the answer comes from what's
    # left, and "now" is the 400.0 hour rather than the elapsed one.
    assert result.start_now.start == NOW
    assert result.start_now.mean_gco2_per_kwh == pytest.approx(400.0)
    assert result.best.start == NOW + timedelta(hours=1)
    assert result.best.mean_gco2_per_kwh == pytest.approx(390.0)


def test_the_hour_in_progress_is_still_the_start_now_baseline() -> None:
    # 30 minutes into the 12:00 hour, "now" is still the 12:00 point — dropping it would
    # silently redefine "start now" as the top of the next hour.
    result = cs.plan(_points([331.0, 500.0]), 1, NOW + timedelta(minutes=30))

    assert result is not None
    assert result.start_now.start == NOW
    assert result.start_now.mean_gco2_per_kwh == pytest.approx(331.0)


def test_a_fully_elapsed_forecast_is_rejected_rather_than_recommending_yesterday() -> None:
    points = _points([300.0, 310.0], start=NOW - timedelta(hours=5))

    assert cs.plan(points, 1, NOW) is None


# --- contiguity ---------------------------------------------------------------------


def test_a_window_never_spans_a_gap_in_the_forecast() -> None:
    # 12:00 and 13:00, then a hole, then 16:00 and 17:00. A 2 h window is only legitimate
    # inside one of those runs; averaging 13:00 with 16:00 would invent data.
    points = [
        cs.ForecastPoint(start=NOW, gco2_per_kwh=400.0),
        cs.ForecastPoint(start=NOW + timedelta(hours=1), gco2_per_kwh=400.0),
        cs.ForecastPoint(start=NOW + timedelta(hours=4), gco2_per_kwh=100.0),
        cs.ForecastPoint(start=NOW + timedelta(hours=5), gco2_per_kwh=100.0),
    ]

    result = cs.plan(points, 2, NOW)

    assert result is not None
    assert result.best.start == NOW + timedelta(hours=4)
    assert result.best.end == NOW + timedelta(hours=6)
    assert result.best.mean_gco2_per_kwh == pytest.approx(100.0)


def test_a_gap_before_the_window_fits_makes_the_question_unanswerable() -> None:
    # Only one usable hour before the hole, so a 2 h job cannot start now at all — and a
    # saving quoted against a window that can't run is worse than no answer.
    points = [
        cs.ForecastPoint(start=NOW, gco2_per_kwh=400.0),
        cs.ForecastPoint(start=NOW + timedelta(hours=3), gco2_per_kwh=100.0),
        cs.ForecastPoint(start=NOW + timedelta(hours=4), gco2_per_kwh=100.0),
    ]

    assert cs.plan(points, 2, NOW) is None


def test_out_of_order_points_are_sorted_before_use() -> None:
    ordered = _points([400.0, 100.0, 400.0])
    shuffled = [ordered[2], ordered[0], ordered[1]]

    assert cs.plan(shuffled, 1, NOW) == cs.plan(ordered, 1, NOW)


# --- the golden fixture: §1 of the design note, executable --------------------------


def test_the_recorded_tr_grid_is_nearly_flat() -> None:
    values = [p.gco2_per_kwh for p in real_tr_points()]

    assert len(values) == 25
    assert min(values) == pytest.approx(324.0)
    assert max(values) == pytest.approx(383.0)
    # 1.18x, not the 2-5x that hydro/wind-heavy grids swing. This is the number the whole
    # design note hangs on, so it is asserted rather than described.
    assert max(values) / min(values) == pytest.approx(1.18, abs=0.01)


@pytest.mark.parametrize(
    ("duration", "now_mean", "best_mean", "defer_hours", "saving_pct"),
    [
        (1, 331.0, 324.0, 6, 2.1),
        (3, 330.7, 325.0, 4, 1.7),
        (6, 328.7, 327.5, 1, 0.4),
        (12, 334.2, 334.2, 0, 0.0),  # a full half-day: waiting buys literally nothing
    ],
)
def test_the_real_tr_savings_are_single_digit(
    duration: int, now_mean: float, best_mean: float, defer_hours: int, saving_pct: float
) -> None:
    result = cs.plan(real_tr_points(), duration, REAL_TR_NOW)

    assert result is not None
    assert result.start_now.mean_gco2_per_kwh == pytest.approx(now_mean, abs=0.05)
    assert result.best.mean_gco2_per_kwh == pytest.approx(best_mean, abs=0.05)
    assert result.defer_hours == defer_hours
    assert result.saving_pct == pytest.approx(saving_pct, abs=0.05)


def test_the_folk_wisdom_hour_is_the_worst_hour_on_this_grid() -> None:
    # "Defer the batch job to 03:00 when the grid is clean" is the premise this feature was
    # parked under. On the real Turkish grid 03:00Z is the *dirtiest* hour of the 25, and
    # following that advice would emit ~16% more, not less.
    points = real_tr_points()
    at_0300 = next(p for p in points if p.start.hour == 3)

    assert at_0300.gco2_per_kwh == max(p.gco2_per_kwh for p in points)
    assert at_0300.gco2_per_kwh / points[0].gco2_per_kwh == pytest.approx(1.157, abs=0.005)
