# tests/payloads.py
"""Recorded upstream payloads, shared by the provider and scheduler tests.

Not a test module (pytest collects `test_*.py`), just the bytes the API really sent. Keeping
one copy means the scheduler's golden numbers and the provider's parsing are pinned to the
*same* recorded response rather than to two hand-typed approximations of it.
"""

from __future__ import annotations

from datetime import datetime

from app.services.carbon_scheduler import ForecastPoint

# GET /carbon-intensity/forecast?zone=TR against api.electricitymaps.com/v4, recorded verbatim
# on 2026-08-14T12:12:38Z. 25 hourly points ≈ now + 24 h; entries carry these two keys only.
# This is the source of every number in §1 of docs/design-notes/carbon-aware-scheduling.md —
# including the finding that 03:00Z is the *dirtiest* hour on this grid, not the cleanest.
REAL_V4_FORECAST_PAYLOAD = {
    "zone": "TR",
    "forecast": [
        {"carbonIntensity": 331, "datetime": "2026-08-14T12:00:00.000Z"},
        {"carbonIntensity": 328, "datetime": "2026-08-14T13:00:00.000Z"},
        {"carbonIntensity": 333, "datetime": "2026-08-14T14:00:00.000Z"},
        {"carbonIntensity": 329, "datetime": "2026-08-14T15:00:00.000Z"},
        {"carbonIntensity": 326, "datetime": "2026-08-14T16:00:00.000Z"},
        {"carbonIntensity": 325, "datetime": "2026-08-14T17:00:00.000Z"},
        {"carbonIntensity": 324, "datetime": "2026-08-14T18:00:00.000Z"},
        {"carbonIntensity": 330, "datetime": "2026-08-14T19:00:00.000Z"},
        {"carbonIntensity": 333, "datetime": "2026-08-14T20:00:00.000Z"},
        {"carbonIntensity": 341, "datetime": "2026-08-14T21:00:00.000Z"},
        {"carbonIntensity": 351, "datetime": "2026-08-14T22:00:00.000Z"},
        {"carbonIntensity": 359, "datetime": "2026-08-14T23:00:00.000Z"},
        {"carbonIntensity": 355, "datetime": "2026-08-15T00:00:00.000Z"},
        {"carbonIntensity": 370, "datetime": "2026-08-15T01:00:00.000Z"},
        {"carbonIntensity": 374, "datetime": "2026-08-15T02:00:00.000Z"},
        {"carbonIntensity": 383, "datetime": "2026-08-15T03:00:00.000Z"},
        {"carbonIntensity": 358, "datetime": "2026-08-15T04:00:00.000Z"},
        {"carbonIntensity": 358, "datetime": "2026-08-15T05:00:00.000Z"},
        {"carbonIntensity": 355, "datetime": "2026-08-15T06:00:00.000Z"},
        {"carbonIntensity": 344, "datetime": "2026-08-15T07:00:00.000Z"},
        {"carbonIntensity": 339, "datetime": "2026-08-15T08:00:00.000Z"},
        {"carbonIntensity": 332, "datetime": "2026-08-15T09:00:00.000Z"},
        {"carbonIntensity": 342, "datetime": "2026-08-15T10:00:00.000Z"},
        {"carbonIntensity": 335, "datetime": "2026-08-15T11:00:00.000Z"},
        {"carbonIntensity": 332, "datetime": "2026-08-15T12:00:00.000Z"},
    ],
    "updatedAt": "2026-08-14T12:12:38.406Z",
    "temporalGranularity": "hourly",
}

# First point of that payload: the "now" the recorded forecast was issued against.
REAL_TR_NOW = datetime.fromisoformat("2026-08-14T12:00:00.000Z")


def real_tr_points() -> list[ForecastPoint]:
    """The recorded series as scheduler input, built straight from the payload so the pure
    tests never depend on the provider's parser to reproduce the note's arithmetic."""
    return [
        ForecastPoint(
            start=datetime.fromisoformat(entry["datetime"]),
            gco2_per_kwh=float(entry["carbonIntensity"]),
        )
        for entry in REAL_V4_FORECAST_PAYLOAD["forecast"]
    ]
