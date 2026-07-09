# app/services/waste_analyzer.py
"""Rightsizing logic: a CPU-utilization series + provisioned cores → a verdict and a
recommended core count.

Pure functions over plain Python numbers (no pandas here — the route hands us a list of
percentages), which keeps them trivially unit-testable with golden values. p95, not the
average, drives the recommendation: sizing to the mean throttles under peaks, so we size
to the 95th percentile plus headroom — the same reasoning VPA/Goldilocks use.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from app.core import constants


@dataclass(frozen=True)
class Utilization:
    avg_cpu_pct: float
    p95_cpu_pct: float
    max_cpu_pct: float


def _percentile(sorted_vals: Sequence[float], pct: float) -> float:
    """Linear-interpolation percentile (numpy's default 'linear' method), reimplemented
    so the analyzer stays dependency-free and the math is auditable on paper."""
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    rank = (pct / 100.0) * (n - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return sorted_vals[lo]
    frac = rank - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def summarize(samples: Sequence[float]) -> Utilization:
    """Average / p95 / max of a CPU-utilization series (percentages)."""
    if not samples:
        raise ValueError("cannot summarize an empty sample series")
    ordered = sorted(samples)
    return Utilization(
        avg_cpu_pct=sum(ordered) / len(ordered),
        p95_cpu_pct=_percentile(ordered, 95.0),
        max_cpu_pct=ordered[-1],
    )


def verdict(p95_cpu_pct: float) -> str:
    """over / right / under, by p95 utilization. Boundaries (40, 90) read as right-sized."""
    if p95_cpu_pct < constants.OVER_PROVISIONED_P95_PCT:
        return "over_provisioned"
    if p95_cpu_pct > constants.UNDER_PROVISIONED_P95_PCT:
        return "under_provisioned"
    return "right_sized"


def recommend_cores(
    p95_cpu_pct: float,
    provisioned_cores: int,
    target_util: float = constants.RECOMMEND_TARGET_UTIL,
) -> int:
    """Smallest core count that lands p95 utilization at/under the headroom target.

    p95 is a percentage of the *provisioned* cores, so the absolute peak load is
    `p95/100 × provisioned`. We want the smallest `rec` with `peak_load / rec ≤ target`.
    Can exceed provisioned for an under-provisioned workload — that's a scale-up hint.
    """
    peak_load_cores = (p95_cpu_pct / 100.0) * provisioned_cores
    if peak_load_cores <= 0:
        return 1
    return max(1, math.ceil(peak_load_cores / target_util))
