# app/models/schemas.py
"""Pydantic request/response models. feature/data-pipeline adds the /regions
schema; the full /analyze contract lands with feature/carbon-calc."""

from __future__ import annotations

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: str
    data_loaded: bool


class RegionResponse(BaseModel):
    """One row of the carbon-intensity lookup, as returned by GET /regions."""

    code: str  # ISO-3166-1 alpha-2, the `region` key used by /analyze
    name: str
    gco2_per_kwh: float
    year: int  # the year this yearly-average intensity is from
