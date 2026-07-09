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


@lru_cache
def get_settings() -> Settings:
    return Settings()
