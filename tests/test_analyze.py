# tests/test_analyze.py
"""End-to-end /analyze tests through the TestClient (real startup data loaded).

Covers both input modes, the over/under verdict paths, and the error contracts
(404 unknown region/vm, 422 mode-validation)."""

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def client() -> TestClient:
    with TestClient(create_app()) as c:
        yield c


def test_analyze_dataset_mode_over_provisioned(client: TestClient) -> None:
    # sample-0000 is a lightly-used 4-core VM (p95 ≈ 5.9%) ⇒ strongly over-provisioned.
    resp = client.post(
        "/analyze",
        json={"workload": {"source": "dataset", "vm_id": "sample-0000"}, "region": "TR"},
    )
    assert resp.status_code == 200
    body = resp.json()

    assert body["provisioning"]["verdict"] == "over_provisioned"
    assert body["provisioning"]["recommended_cores"] == 1
    assert body["provisioning"]["waste_ratio"] == pytest.approx(0.75)  # 3 of 4 cores

    # Response echoes its assumptions and stays honest about scope.
    assert body["energy"]["assumptions"]["pue"] == 1.10
    assert body["energy"]["assumptions"]["utilization_model"] == "linear"
    assert body["energy"]["wasted_kwh_per_month"] > 0
    assert body["carbon"]["region"] == "TR"
    assert body["carbon"]["grid_intensity_gco2_per_kwh"] > 0
    assert body["carbon"]["wasted_kgco2_per_month"] > 0
    assert "embodied carbon" in body["carbon"]["note"]


def test_analyze_dataset_what_if_override(client: TestClient) -> None:
    # Supplying provisioned overrides the VM's real 4 cores with an 8-core "what-if".
    resp = client.post(
        "/analyze",
        json={
            "workload": {"source": "dataset", "vm_id": "sample-0000"},
            "provisioned": {"cores": 8, "memory_gb": 32},
            "region": "TR",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["provisioning"]["recommended_cores"] == 1
    assert body["provisioning"]["waste_ratio"] == pytest.approx(0.875)  # 7 of 8


def test_analyze_inline_over_provisioned(client: TestClient) -> None:
    resp = client.post(
        "/analyze",
        json={
            "workload": {
                "source": "inline",
                "samples": [{"cpu_pct": 5.0} for _ in range(10)],
            },
            "provisioned": {"cores": 4, "memory_gb": 16},
            "region": "FR",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["provisioning"]["verdict"] == "over_provisioned"
    assert body["provisioning"]["recommended_cores"] == 1
    assert body["utilization"]["p95_cpu_pct"] == pytest.approx(5.0)


def test_analyze_inline_under_provisioned_has_no_reclaimable_waste(client: TestClient) -> None:
    resp = client.post(
        "/analyze",
        json={
            "workload": {
                "source": "inline",
                "samples": [{"cpu_pct": 95.0} for _ in range(10)],
            },
            "provisioned": {"cores": 2, "memory_gb": 8},
            "region": "US",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["provisioning"]["verdict"] == "under_provisioned"
    assert body["provisioning"]["recommended_cores"] == 3  # scale-up hint
    assert body["provisioning"]["waste_ratio"] == 0.0
    assert body["energy"]["wasted_kwh_per_month"] == 0.0
    assert body["carbon"]["wasted_kgco2_per_month"] == 0.0


def test_analyze_unknown_region_404(client: TestClient) -> None:
    resp = client.post(
        "/analyze",
        json={"workload": {"source": "dataset", "vm_id": "sample-0000"}, "region": "QQ"},
    )
    assert resp.status_code == 404
    assert "region" in resp.json()["detail"]


def test_analyze_unknown_vm_404(client: TestClient) -> None:
    resp = client.post(
        "/analyze",
        json={"workload": {"source": "dataset", "vm_id": "does-not-exist"}, "region": "TR"},
    )
    assert resp.status_code == 404
    assert "vm_id" in resp.json()["detail"]


def test_analyze_inline_requires_provisioned_422(client: TestClient) -> None:
    resp = client.post(
        "/analyze",
        json={
            "workload": {"source": "inline", "samples": [{"cpu_pct": 10.0}]},
            "region": "TR",
        },
    )
    assert resp.status_code == 422


def test_analyze_dataset_requires_vm_id_422(client: TestClient) -> None:
    resp = client.post(
        "/analyze",
        json={"workload": {"source": "dataset"}, "region": "TR"},
    )
    assert resp.status_code == 422
