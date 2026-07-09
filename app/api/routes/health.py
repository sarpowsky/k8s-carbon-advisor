# app/api/routes/health.py
"""GET /health — liveness + readiness signal.

data_loaded is the field that matters: K8s readiness should fail if startup data
loading failed, so traffic is never routed to a pod that can't serve real answers.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.models.schemas import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    data_loaded = getattr(request.app.state, "data_loaded", False)
    return HealthResponse(status="ok", data_loaded=data_loaded)
