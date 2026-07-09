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


@lru_cache
def get_settings() -> Settings:
    return Settings()
