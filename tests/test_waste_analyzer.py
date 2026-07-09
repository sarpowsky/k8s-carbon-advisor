# tests/test_waste_analyzer.py
"""Unit tests for the rightsizing logic — verdict boundaries and the p95+headroom
recommendation, on inputs simple enough to check by hand.
"""

import pytest

from app.services import waste_analyzer as wa


def test_summarize_constant_series() -> None:
    u = wa.summarize([10.0] * 100)
    assert u.avg_cpu_pct == pytest.approx(10.0)
    assert u.p95_cpu_pct == pytest.approx(10.0)
    assert u.max_cpu_pct == pytest.approx(10.0)


def test_summarize_p95_linear_method() -> None:
    # 0..100 (101 points): p95 rank = 0.95 * 100 = 95.0 → exactly the value 95.
    u = wa.summarize(list(range(101)))
    assert u.avg_cpu_pct == pytest.approx(50.0)
    assert u.p95_cpu_pct == pytest.approx(95.0)
    assert u.max_cpu_pct == pytest.approx(100.0)


def test_summarize_rejects_empty() -> None:
    with pytest.raises(ValueError):
        wa.summarize([])


@pytest.mark.parametrize(
    "p95,expected",
    [
        (0.0, "over_provisioned"),
        (39.9, "over_provisioned"),
        (40.0, "right_sized"),  # boundary reads as right-sized
        (70.0, "right_sized"),
        (90.0, "right_sized"),  # boundary reads as right-sized
        (90.1, "under_provisioned"),
        (100.0, "under_provisioned"),
    ],
)
def test_verdict_boundaries(p95: float, expected: str) -> None:
    assert wa.verdict(p95) == expected


def test_recommend_cores_over_provisioned() -> None:
    # p95 5% of 4 cores ⇒ peak load 0.2 cores ⇒ ceil(0.2 / 0.7) = 1.
    assert wa.recommend_cores(5.0, 4) == 1


def test_recommend_cores_at_target_is_exact() -> None:
    # p95 70% of 4 cores ⇒ peak 2.8 ⇒ 2.8 / 0.7 = 4.0 exactly, no rounding up.
    assert wa.recommend_cores(70.0, 4) == 4


def test_recommend_cores_can_scale_up() -> None:
    # Under-provisioned: p95 95% of 2 cores ⇒ peak 1.9 ⇒ ceil(1.9 / 0.7) = 3 (> provisioned).
    assert wa.recommend_cores(95.0, 2) == 3


def test_recommend_cores_floor_is_one() -> None:
    assert wa.recommend_cores(0.0, 8) == 1
