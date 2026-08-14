# app/services/carbon_calculator.py
"""Operational-carbon math: wasted cores → wasted kWh/month → wasted kgCO2/month.

The four-step chain from 01_ARCHITECTURE.md §4, as small pure functions taking their
coefficients as plain parameters. Grid intensity is a parameter (not a hard-coded
lookup) on purpose: that's the seam where a real-time Electricity Maps call would later
drop in without touching this module.

Operational energy only — the SCI 'M' (embodied carbon) term is deliberately excluded;
the /analyze response says so.
"""

from __future__ import annotations

from app.core import constants


def watts_per_core(utilization_fraction: float, w_min: float, w_max: float) -> float:
    """CCF linear power model: idle draw plus a straight-line ramp to max at 100% util.
    `utilization_fraction` is 0..1 (avg CPU / 100); clamped to keep it physical."""
    u = min(max(utilization_fraction, 0.0), 1.0)
    return w_min + u * (w_max - w_min)


def wasted_watts(wasted_cores: float, w_per_core: float, pue: float) -> float:
    """Reclaimable power draw: idle-to-lightly-used cores × per-core watts × PUE."""
    return wasted_cores * w_per_core * pue


def monthly_kwh(watts: float, hours_per_month: int = constants.HOURS_PER_MONTH) -> float:
    """Average watts held for a month → kWh (÷1000 for W→kW)."""
    return watts * hours_per_month / 1000.0


def kgco2(kwh: float, grid_gco2_per_kwh: float) -> float:
    """kWh × grid intensity (gCO2/kWh) → kgCO2 (÷1000 for g→kg). Duration-agnostic, so
    /forecast can price a one-off job with the same arithmetic /analyze prices a month."""
    return kwh * grid_gco2_per_kwh / 1000.0


def monthly_kgco2(kwh: float, grid_gco2_per_kwh: float) -> float:
    """Monthly-framed alias of kgco2(), kept as the name the /analyze chain reads by."""
    return kgco2(kwh, grid_gco2_per_kwh)
