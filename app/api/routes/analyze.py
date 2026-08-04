# app/api/routes/analyze.py
"""POST /analyze — the endpoint the whole app exists for.

Thin glue: resolve the usage series + provisioning (from a bundled trace or the inline
payload), run the pure waste_analyzer + carbon_calculator functions, and echo the
assumptions back so the estimate is never a black box. All pandas lives behind the
DataStore; this route only touches plain Python.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.core import constants
from app.core.config import get_settings
from app.models.schemas import (
    AnalyzeRequest,
    AnalyzeResponse,
    CarbonOut,
    EnergyAssumptions,
    EnergyOut,
    ProvisioningOut,
    UtilizationOut,
)
from app.services import carbon_calculator as cc
from app.services import waste_analyzer as wa

router = APIRouter(tags=["analyze"])

# The note must track where the intensity actually came from — keeping the "yearly
# average" claim while serving a live reading would make the response lie about itself.
NOTE_PREFIX = "Operational energy only; embodied carbon (SCI 'M' term) excluded. "
INTENSITY_NOTES: dict[str, str] = {
    "yearly_average": "Grid intensity is a yearly national average, not real-time.",
    "live": "Grid intensity is a real-time reading from Electricity Maps.",
    "live_stale": (
        "Grid intensity is the last successful Electricity Maps reading; refreshing it is "
        "currently failing, so this value may be out of date."
    ),
}


@router.post("/analyze", response_model=AnalyzeResponse)
async def analyze(req: AnalyzeRequest, request: Request) -> AnalyzeResponse:
    store = getattr(request.app.state, "store", None)
    if store is None:
        # Data failed to load at startup; readiness (/health) already reflects this.
        raise HTTPException(status_code=503, detail="data not loaded")

    # Region must be known — it supplies the grid intensity for the carbon step. The CSV
    # stays the region *catalog* (it's what /regions lists), so an unknown code is still a
    # 404 here regardless of what the live provider could or couldn't answer.
    average = store.region_intensity(req.region)
    if average is None:
        raise HTTPException(status_code=404, detail=f"unknown region: {req.region}")
    # Upgrade to a live reading where possible; this falls back to `average` on any
    # failure, so it never turns someone else's outage into our 5xx.
    intensity = await request.app.state.intensity.get(req.region, average)

    # Resolve the usage series and provisioned cores per input mode.
    if req.workload.source == "dataset":
        vm = store.vm_series(req.workload.vm_id, req.window_hours)
        if vm is None:
            raise HTTPException(status_code=404, detail=f"unknown vm_id: {req.workload.vm_id}")
        samples = vm.cpu_pct
        # Request provisioning wins (a "what-if"); otherwise use the VM's real cores.
        cores = req.provisioned.cores if req.provisioned else vm.cores
    else:  # inline (validator guarantees samples + provisioned are present)
        samples = [s.cpu_pct for s in req.workload.samples]
        cores = req.provisioned.cores

    # --- Rightsizing ---
    util = wa.summarize(samples)
    verdict = wa.verdict(util.p95_cpu_pct)
    recommended = wa.recommend_cores(util.p95_cpu_pct, cores)
    # Clamp: an under-provisioned VM recommends *more* cores, which isn't reclaimable waste.
    wasted_cores = max(0, cores - recommended)
    waste_ratio = wasted_cores / cores

    # --- Energy + carbon (the §4 chain) ---
    settings = get_settings()
    w_per_core = cc.watts_per_core(
        util.avg_cpu_pct / 100.0, settings.watts_per_core_min, settings.watts_per_core_max
    )
    watts = cc.wasted_watts(wasted_cores, w_per_core, settings.pue)
    kwh = cc.monthly_kwh(watts)
    kgco2 = cc.monthly_kgco2(kwh, intensity.gco2_per_kwh)

    return AnalyzeResponse(
        utilization=UtilizationOut(
            avg_cpu_pct=round(util.avg_cpu_pct, 2),
            p95_cpu_pct=round(util.p95_cpu_pct, 2),
            max_cpu_pct=round(util.max_cpu_pct, 2),
        ),
        provisioning=ProvisioningOut(
            verdict=verdict,
            recommended_cores=recommended,
            waste_ratio=round(waste_ratio, 4),
        ),
        energy=EnergyOut(
            wasted_kwh_per_month=round(kwh, 4),
            assumptions=EnergyAssumptions(
                watts_per_core=round(w_per_core, 3),
                watts_per_core_min=settings.watts_per_core_min,
                watts_per_core_max=settings.watts_per_core_max,
                pue=settings.pue,
                hours_per_month=constants.HOURS_PER_MONTH,
                utilization_model=constants.UTILIZATION_MODEL,
            ),
        ),
        carbon=CarbonOut(
            region=req.region,
            grid_intensity_gco2_per_kwh=intensity.gco2_per_kwh,
            source=intensity.source,
            updated_at=intensity.updated_at,
            is_estimated=intensity.is_estimated,
            wasted_kgco2_per_month=round(kgco2, 4),
            note=NOTE_PREFIX + INTENSITY_NOTES[intensity.source],
        ),
    )
