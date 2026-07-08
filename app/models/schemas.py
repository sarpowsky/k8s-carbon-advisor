# app/models/schemas.py
"""Pydantic request/response models. Branch 1 ships only the health schema;
the full /analyze contract lands with feature/carbon-calc."""

from __future__ import annotations

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: str
    data_loaded: bool
