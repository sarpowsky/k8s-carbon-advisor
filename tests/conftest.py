# tests/conftest.py
"""Suite-wide guard: tests never make a live Electricity Maps call.

Without this, a real token in a developer's `.env` silently changes what the suite tests.
Two concrete failures it prevents: `/analyze` tests asserting `source == "yearly_average"`
start seeing `"live"` and fail on a correctly-working app, and — worse — a plain `pytest`
run quietly spends real quota, of which the free tier has 50 requests per *hour*.

Tests that want the live path build their own provider with a mock transport (see
tests/test_carbon_intensity.py); it is never inherited from the ambient environment.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from app.core.config import get_settings


@pytest.fixture(autouse=True)
def disable_live_intensity(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # An env var outranks the .env file in pydantic-settings, so this wins regardless of
    # what's on disk. Empty is falsy, which is exactly what `from_settings` treats as
    # "no token" — so the app under test builds no HTTP client at all.
    monkeypatch.setenv("ADVISOR_ELECTRICITY_MAPS_TOKEN", "")
    # get_settings is lru_cached; clear it either side so neither the ambient config nor
    # this override leaks across tests.
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
