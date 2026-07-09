# tests/test_health.py
from fastapi.testclient import TestClient

from app.main import create_app


def test_health_ok() -> None:
    # The `with` block runs the lifespan, so data_loaded reflects real startup state.
    # The bundled CSVs are committed, so a healthy startup reports data_loaded=True.
    with TestClient(create_app()) as client:
        resp = client.get("/health")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "data_loaded": True}
