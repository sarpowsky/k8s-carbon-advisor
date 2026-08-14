# app/models/schemas.py
"""Pydantic request/response models. feature/data-pipeline added the /regions
schema; feature/carbon-calc adds the full /analyze contract below."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator


class HealthResponse(BaseModel):
    status: str
    data_loaded: bool


class RegionResponse(BaseModel):
    """One row of the carbon-intensity lookup, as returned by GET /regions."""

    code: str  # ISO-3166-1 alpha-2, the `region` key used by /analyze
    name: str
    gco2_per_kwh: float
    year: int  # the year this yearly-average intensity is from


# --- POST /analyze — request ------------------------------------------------------


class InlineSample(BaseModel):
    """One point of a client-supplied usage series (inline mode)."""

    timestamp: str | None = None  # optional label; the math only needs cpu_pct
    cpu_pct: float = Field(ge=0, le=100)


class Provisioned(BaseModel):
    cores: int = Field(gt=0)
    memory_gb: float = Field(gt=0)


class Workload(BaseModel):
    # dataset: pull the usage series (and default provisioning) from a bundled VM trace.
    # inline: the client supplies the series directly.
    source: Literal["dataset", "inline"]
    vm_id: str | None = None  # required for dataset mode
    samples: list[InlineSample] | None = None  # required for inline mode


class AnalyzeRequest(BaseModel):
    workload: Workload
    # Optional in dataset mode (defaults to the VM's own provisioning); required inline.
    provisioned: Provisioned | None = None
    region: str  # ISO code; must exist in /regions
    window_hours: int = Field(default=24, gt=0, le=168)

    @model_validator(mode="after")
    def _check_mode(self) -> AnalyzeRequest:
        if self.workload.source == "dataset":
            if not self.workload.vm_id:
                raise ValueError("dataset mode requires workload.vm_id")
        else:  # inline
            if not self.workload.samples:
                raise ValueError("inline mode requires a non-empty workload.samples")
            if self.provisioned is None:
                raise ValueError("inline mode requires provisioned cores/memory")
        return self


# --- POST /analyze — response -----------------------------------------------------


class UtilizationOut(BaseModel):
    avg_cpu_pct: float
    p95_cpu_pct: float
    max_cpu_pct: float


class ProvisioningOut(BaseModel):
    verdict: Literal["over_provisioned", "under_provisioned", "right_sized"]
    recommended_cores: int
    waste_ratio: float  # wasted / provisioned cores, 0..1


class EnergyAssumptions(BaseModel):
    watts_per_core: float  # interpolated at this workload's avg utilization
    watts_per_core_min: float
    watts_per_core_max: float
    pue: float
    hours_per_month: int
    utilization_model: str


class EnergyOut(BaseModel):
    wasted_kwh_per_month: float
    assumptions: EnergyAssumptions


class CarbonOut(BaseModel):
    region: str
    grid_intensity_gco2_per_kwh: float
    # Provenance of the number above. "live" = a fresh Electricity Maps reading;
    # "live_stale" = the last good reading, served because a refresh failed;
    # "yearly_average" = the bundled CSV (no token, or the live path fell back).
    source: Literal["live", "live_stale", "yearly_average"]
    updated_at: str | None = None  # upstream timestamp; live readings only
    is_estimated: bool | None = None  # upstream modelled the value rather than measuring it
    wasted_kgco2_per_month: float
    note: str


class AnalyzeResponse(BaseModel):
    utilization: UtilizationOut
    provisioning: ProvisioningOut
    energy: EnergyOut
    carbon: CarbonOut


# --- GET /forecast/{region} — response --------------------------------------------


class ForecastWindow(BaseModel):
    """A candidate run window. Timestamps are ISO-8601 UTC; `end` is exclusive."""

    start: str
    end: str
    mean_gco2_per_kwh: float
    kgco2: float | None = None  # this window's emissions; only when ?energy_kwh= was given


class ForecastResponse(BaseModel):
    region: str
    zone: str  # the Electricity Maps zone the region resolved to
    duration_hours: int
    horizon_hours: int  # forecast hours still ahead of us — the search space we actually had
    # No "yearly_average" here: there is no offline forecast, so an unavailable one is a 503
    # rather than a quietly-degraded 200.
    source: Literal["live", "live_stale"]
    updated_at: str | None = None  # upstream `updatedAt`
    start_now: ForecastWindow
    best: ForecastWindow
    defer_hours: int  # 0 when starting now is already the best answer
    saving_pct: float  # 0.0 in that case, and it is meant to be read that way
    kgco2_saved: float | None = None  # only when ?energy_kwh= was given
    note: str
