# app/api/routes/regions.py
"""GET /regions — the carbon-intensity lookup, straight from the bundled CSV.

These `code` values are the valid `region` inputs for /analyze, so this endpoint
doubles as the discovery list for the client.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.models.schemas import RegionResponse

router = APIRouter(tags=["regions"])


@router.get("/regions", response_model=list[RegionResponse])
async def regions(request: Request) -> list[RegionResponse]:
    store = getattr(request.app.state, "store", None)
    if store is None:
        # Data failed to load at startup; readiness (/health) already reflects this.
        raise HTTPException(status_code=503, detail="data not loaded")
    return [RegionResponse(**row) for row in store.regions()]
