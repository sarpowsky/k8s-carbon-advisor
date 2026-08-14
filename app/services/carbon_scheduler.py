# app/services/carbon_scheduler.py
"""Carbon-aware scheduling: given an hourly grid-intensity forecast, find the cleanest
contiguous window to run a job of a given length — and say plainly when waiting buys nothing.

Pure functions: no HTTP, no pandas, no clock of its own (`now` is a parameter). Same split
`carbon_calculator` uses beside `carbon_intensity` — the arithmetic lives here and is testable
without a network, while the fallible upstream call stays in the provider.

Three rules keep the recommendation honest:

* **Ties go to the earliest window.** A flat grid must recommend "now", not invent a reason
  to wait. Turkey is nearly flat, so this is the common case, not a corner case.
* **Windows never span a gap.** A mean is only reported over hours we actually have data
  for; a missing hour splits the forecast rather than being averaged over.
* **The past is never recommended.** A cached forecast outlives the hours it describes, so
  points whose hour has fully elapsed are dropped before anything is compared.

See docs/design-notes/carbon-aware-scheduling.md.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

# Upstream serves `temporalGranularity: "hourly"`, so one point covers [start, start + 1h).
POINT_DURATION = timedelta(hours=1)


@dataclass(frozen=True)
class ForecastPoint:
    """One hour of forecast grid intensity. `start` is timezone-aware (upstream is UTC)."""

    start: datetime
    gco2_per_kwh: float


@dataclass(frozen=True)
class Window:
    """A contiguous run of hours a job could occupy, and its mean intensity."""

    start: datetime
    end: datetime
    mean_gco2_per_kwh: float


@dataclass(frozen=True)
class Plan:
    """The answer: run now, or wait `defer_hours` and emit `saving_pct` less."""

    start_now: Window
    best: Window
    saving_pct: float  # 0.0 when starting now is already optimal
    defer_hours: int  # 0 when best == start_now


def usable_points(points: Sequence[ForecastPoint], now: datetime) -> list[ForecastPoint]:
    """Points whose hour has not fully elapsed, oldest first.

    The hour *containing* `now` is kept: it is the "start now" baseline, and dropping it
    would silently redefine "now" as the top of the next hour.
    """
    return sorted((p for p in points if p.start + POINT_DURATION > now), key=lambda p: p.start)


def plan(points: Sequence[ForecastPoint], duration_hours: int, now: datetime) -> Plan | None:
    """Cheapest contiguous `duration_hours` window vs. starting now.

    Returns None when the question can't be answered honestly: a non-positive duration, an
    empty or fully-elapsed forecast, or a horizon too short to fit even one window starting
    now. The caller turns that into a 503 rather than guessing.
    """
    if duration_hours < 1:
        return None

    future = usable_points(points, now)
    if not future:
        return None

    runs = _contiguous_runs(future)
    # The baseline must start at the first usable hour, so it lives in the first run. If that
    # run is too short the job cannot start now at all, and there is no saving to quote
    # against — a later window would be a different question than the one asked.
    if len(runs[0]) < duration_hours:
        return None
    baseline = _window(runs[0][:duration_hours])

    best = baseline
    for run in runs:
        for i in range(len(run) - duration_hours + 1):
            candidate = _window(run[i : i + duration_hours])
            # Strict <: the baseline is the earliest window and wins every tie, so a flat
            # forecast returns "now" with a 0% saving.
            if candidate.mean_gco2_per_kwh < best.mean_gco2_per_kwh:
                best = candidate

    saving_pct = 0.0
    if baseline.mean_gco2_per_kwh > 0:
        delta = baseline.mean_gco2_per_kwh - best.mean_gco2_per_kwh
        saving_pct = max(delta / baseline.mean_gco2_per_kwh * 100.0, 0.0)
    defer_hours = round((best.start - baseline.start).total_seconds() / 3600)

    return Plan(
        start_now=baseline,
        best=best,
        saving_pct=saving_pct,
        defer_hours=int(defer_hours),
    )


def _window(points: Sequence[ForecastPoint]) -> Window:
    """Mean intensity over an already-contiguous run of points."""
    mean = sum(p.gco2_per_kwh for p in points) / len(points)
    return Window(
        start=points[0].start,
        end=points[-1].start + POINT_DURATION,
        mean_gco2_per_kwh=mean,
    )


def _contiguous_runs(points: Sequence[ForecastPoint]) -> list[list[ForecastPoint]]:
    """Split sorted points into runs of exactly-hourly steps.

    A gap (or a duplicated timestamp, whose step is 0) starts a new run, so no window ever
    averages across hours the forecast didn't cover.
    """
    runs: list[list[ForecastPoint]] = []
    for point in points:
        if runs and point.start - runs[-1][-1].start == POINT_DURATION:
            runs[-1].append(point)
        else:
            runs.append([point])
    return runs
