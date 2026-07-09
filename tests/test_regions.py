# tests/test_regions.py
from fastapi.testclient import TestClient

from app.main import create_app


def test_regions_lists_countries() -> None:
    with TestClient(create_app()) as client:
        resp = client.get("/regions")

    assert resp.status_code == 200
    regions = resp.json()
    assert isinstance(regions, list)
    assert len(regions) > 100  # OWID covers ~200 countries

    # Every row matches the RegionResponse contract.
    for r in regions:
        assert set(r) == {"code", "name", "gco2_per_kwh", "year"}
        assert len(r["code"]) == 2  # ISO-3166-1 alpha-2
        assert r["gco2_per_kwh"] >= 0

    # A known region is present and usable as an /analyze `region` key.
    codes = {r["code"] for r in regions}
    assert {"TR", "US", "FR"} <= codes
