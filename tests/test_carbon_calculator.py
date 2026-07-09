# tests/test_carbon_calculator.py
"""Golden-value tests for the pure carbon math. The worked example below is the one to
hand-compute on paper for the mentor check-in — every constant is spelled out.
"""

import pytest

from app.services import carbon_calculator as cc


def test_watts_per_core_linear_interpolation() -> None:
    # CCF linear model between idle (0.74) and max (3.5).
    assert cc.watts_per_core(0.0, 0.74, 3.5) == pytest.approx(0.74)  # idle
    assert cc.watts_per_core(1.0, 0.74, 3.5) == pytest.approx(3.5)  # 100%
    # 20% util: 0.74 + 0.20 * (3.5 - 0.74) = 0.74 + 0.552 = 1.292
    assert cc.watts_per_core(0.20, 0.74, 3.5) == pytest.approx(1.292)


def test_watts_per_core_clamps_out_of_range() -> None:
    assert cc.watts_per_core(-0.5, 0.74, 3.5) == pytest.approx(0.74)
    assert cc.watts_per_core(2.0, 0.74, 3.5) == pytest.approx(3.5)


def test_full_chain_golden_values() -> None:
    # Worked example: 4 provisioned cores, rightsized to 2 ⇒ 2 wasted cores, running at
    # 20% avg utilization, PUE 1.1, in a 400 gCO2/kWh grid.
    w_per_core = cc.watts_per_core(0.20, 0.74, 3.5)  # 1.292 W
    watts = cc.wasted_watts(wasted_cores=2, w_per_core=w_per_core, pue=1.1)
    # 2 * 1.292 * 1.1 = 2.8424 W
    assert watts == pytest.approx(2.8424)

    kwh = cc.monthly_kwh(watts)  # 2.8424 * 730 / 1000
    assert kwh == pytest.approx(2.074952)

    kgco2 = cc.monthly_kgco2(kwh, grid_gco2_per_kwh=400)  # 2.074952 * 400 / 1000
    assert kgco2 == pytest.approx(0.8299808)


def test_zero_waste_is_zero_footprint() -> None:
    # Nothing wasted ⇒ nothing to reclaim, regardless of grid intensity.
    watts = cc.wasted_watts(wasted_cores=0, w_per_core=1.292, pue=1.1)
    assert watts == 0.0
    assert cc.monthly_kwh(watts) == 0.0
    assert cc.monthly_kgco2(cc.monthly_kwh(watts), 800) == 0.0
