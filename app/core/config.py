# app/core/config.py
"""Application settings — env-driven via pydantic-settings.

Every value is overridable by an ADVISOR_-prefixed env var, which is the
K8s-native config pattern: e.g. change PUE later via a Deployment env var
without rebuilding the image.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core import constants


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ADVISOR_",
        env_file=".env",
        extra="ignore",
    )

    app_name: str = "Kubernetes Resource & Carbon Advisor"
    version: str = "0.1.0"
    # Directory holding the bundled CSVs (populated by feature/data-pipeline).
    data_dir: Path = Path("app/data")

    # Carbon-math knobs. Defaults are the documented coefficients in constants.py;
    # exposed here so a Deployment can retune them via ADVISOR_PUE etc. without a
    # rebuild — the K8s-native "change config, not image" pattern.
    pue: float = constants.DEFAULT_PUE
    watts_per_core_min: float = constants.WATTS_PER_CORE_MIN
    watts_per_core_max: float = constants.WATTS_PER_CORE_MAX

    # --- Electricity Maps (real-time grid intensity) -----------------------------
    # Absent token = the live path is disabled and /analyze serves the yearly-average
    # CSV, exactly as before. That's the default, so CI needs no secret.
    # Supply via a K8s Secret -> env var; never commit it (.env is gitignored).
    electricity_maps_token: str | None = None
    # Versioned base URL. Kept configurable because EM's own docs currently disagree on
    # whether v3 (api.electricitymap.org) or v4 (api.electricitymaps.com) is current —
    # this makes settling it a one-env-var change. See docs/design-notes/electricity-maps.md.
    electricity_maps_base_url: str = "https://api.electricitymap.org/v3"
    # Upstream refreshes hourly and the free tier allows 50 req/h; half that interval keeps
    # one pod at ~2 req/h/zone, so even the HPA's 5-replica ceiling stays well inside quota.
    carbon_intensity_ttl_s: float = 1800.0
    # Hard cap per attempt. No in-request retry — the CSV fallback *is* the retry path.
    electricity_maps_timeout_s: float = 3.0
    # Optional comma-separated zone allowlist. Empty = try any region. Set it to the one
    # zone the free tier entitles to avoid spending a round trip on a guaranteed 403.
    electricity_maps_zones: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
