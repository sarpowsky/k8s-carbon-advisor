# app/api/routes/forecast.py
"""GET /forecast/{region} — when to run a job, and whether waiting is worth it.

Thin glue, like /analyze: validate the region against the CSV catalog, pull the hourly
forecast from the provider, run the pure `carbon_scheduler` maths, and report the answer
with its provenance attached.

Unlike /analyze this endpoint can genuinely be unavailable. /analyze has the yearly-average
CSV as a floor and therefore never fails; a forecast has no offline equivalent, and
answering with a flat curve would be a recommendation dressed up as data. So every
can't-answer path is a 503 carrying a machine-readable `reason` — see §6 of
docs/design-notes/carbon-aware-scheduling.md. Note the practical consequence: with no token
configured (which is CI, and the deployed pod today) this endpoint always 503s, and
/analyze keeps returning 200 exactly as before.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query, Request

from app.core.config import get_settings
from app.models.schemas import ForecastResponse, ForecastWindow
from app.services import carbon_calculator as cc
from app.services import carbon_scheduler as cs

router = APIRouter(tags=["forecast"])

# Forecast entries carry no `isEstimated` flag (the `latest` endpoint does, and for TR it is
# true), so the honest reading is that every one of these values is modelled. Saying so in
# the payload is the same instinct as the `assumptions` block in /analyze.
NOTE = (
    "Grid intensities are Electricity Maps forecasts: modelled, not measured. All timestamps "
    "are UTC. Operational energy only; embodied carbon (SCI 'M' term) excluded."
)
STALE_SUFFIX = (
    " This forecast is the last one we retrieved successfully; refreshing it is currently "
    "failing, so it may be out of date."
)


def _unavailable(reason: str, message: str) -> HTTPException:
    """503 with a reason a client can branch on, rather than a prose-only error."""
    return HTTPException(status_code=503, detail={"reason": reason, "message": message})


def _iso(moment: datetime) -> str:
    """Aware UTC datetime → the `...Z` form upstream uses, not the `+00:00` Python prefers."""
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _window(window: cs.Window, energy_kwh: float | None) -> ForecastWindow:
    return ForecastWindow(
        start=_iso(window.start),
        end=_iso(window.end),
        mean_gco2_per_kwh=round(window.mean_gco2_per_kwh, 2),
        kgco2=(
            None if energy_kwh is None else round(cc.kgco2(energy_kwh, window.mean_gco2_per_kwh), 4)
        ),
    )


@router.get("/forecast/{region}", response_model=ForecastResponse)
async def forecast(
    region: str,
    request: Request,
    duration_hours: int = Query(
        default=1,
        ge=1,
        description="How long the job runs. The upper bound is ADVISOR_FORECAST_MAX_DURATION_H.",
    ),
    energy_kwh: float | None = Query(
        default=None,
        gt=0,
        description="Optional job energy. Supplied, the saving is also priced in kgCO2.",
    ),
) -> ForecastResponse:
    store = getattr(request.app.state, "store", None)
    if store is None:
        # Data failed to load at startup; readiness (/health) already reflects this.
        raise HTTPException(status_code=503, detail="data not loaded")

    settings = get_settings()
    if duration_hours > settings.forecast_max_duration_h:
        # Beyond the upstream horizon there is nothing to search, so this is a bad request
        # rather than an outage — 422, matching what FastAPI raises for duration_hours < 1.
        raise HTTPException(
            status_code=422,
            detail={
                "reason": "duration_out_of_range",
                "message": (
                    f"duration_hours must be between 1 and {settings.forecast_max_duration_h}"
                ),
            },
        )

    # Same catalog check /analyze does, and for the same reason: the CSV is the single source
    # of valid region keys, whatever the live provider could or couldn't answer.
    if store.region_intensity(region) is None:
        raise HTTPException(status_code=404, detail=f"unknown region: {region}")

    provider = request.app.state.intensity
    if not provider.enabled:
        raise _unavailable(
            "live_forecast_disabled",
            "No Electricity Maps token is configured, and there is no offline forecast to "
            "fall back to. POST /analyze is unaffected and still serves yearly averages.",
        )

    upstream = await provider.get_forecast(region)
    if upstream is None:
        raise _unavailable(
            "upstream_unavailable",
            f"No forecast available for region {region}.",
        )

    now = datetime.now(UTC)
    # Hours already elapsed are dropped here, so a cached forecast can never recommend a
    # window that has been and gone.
    usable = cs.usable_points(upstream.points, now)
    plan = cs.plan(usable, duration_hours, now)
    if plan is None:
        raise _unavailable(
            "horizon_too_short",
            f"The forecast has {len(usable)} usable hour(s) left, which cannot accommodate a "
            f"{duration_hours}-hour window starting now.",
        )

    kgco2_saved = None
    if energy_kwh is not None:
        saved = cc.kgco2(energy_kwh, plan.start_now.mean_gco2_per_kwh) - cc.kgco2(
            energy_kwh, plan.best.mean_gco2_per_kwh
        )
        kgco2_saved = round(saved, 4)

    return ForecastResponse(
        region=region,
        zone=upstream.zone,
        duration_hours=duration_hours,
        horizon_hours=len(usable),
        source=upstream.source,
        updated_at=upstream.updated_at,
        start_now=_window(plan.start_now, energy_kwh),
        best=_window(plan.best, energy_kwh),
        defer_hours=plan.defer_hours,
        saving_pct=round(plan.saving_pct, 2),
        kgco2_saved=kgco2_saved,
        note=NOTE + (STALE_SUFFIX if upstream.source == "live_stale" else ""),
    )
