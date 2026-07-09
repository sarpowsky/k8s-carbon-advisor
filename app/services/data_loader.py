# app/services/data_loader.py
"""Loads the bundled CSVs into in-memory DataFrames once, at startup.

Wrapped in a small DataStore so routes never import pandas directly — the
routes-stay-thin / logic-in-services split from the architecture doc. Both frames
are small and read-only, so one load in the FastAPI lifespan keeps pods stateless
and avoids per-request I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

CARBON_CSV = "carbon_intensity.csv"  # code, name, gco2_per_kwh, year
VM_SAMPLE_CSV = "azure_vm_sample.csv"  # vm_id, timestamp_s, cpu_pct, cores, memory_gb


@dataclass(frozen=True)
class VMSeries:
    """A single VM's usage window: the CPU-utilization series plus how it was
    provisioned. Plain Python so the analyzer/calculator never touch pandas."""

    cpu_pct: list[float]
    cores: int
    memory_gb: float


@dataclass(frozen=True)
class DataStore:
    carbon: pd.DataFrame
    vms: pd.DataFrame

    def regions(self) -> list[dict]:
        """Carbon lookup as plain dicts (RegionResponse shape), sorted by name."""
        return self.carbon.sort_values("name").to_dict(orient="records")

    def region_intensity(self, code: str) -> float | None:
        """Grid intensity (gCO2/kWh) for an ISO code, or None if the region is unknown
        — the route turns None into a 404."""
        match = self.carbon.loc[self.carbon["code"] == code, "gco2_per_kwh"]
        if match.empty:
            return None
        return float(match.iloc[0])

    def vm_series(self, vm_id: str, window_hours: int) -> VMSeries | None:
        """A VM's first `window_hours` of readings (chronological), or None if unknown.

        The sample is a contiguous 5-min grid starting at t=0, so a plain timestamp cut
        is the window. cores/memory are constant per VM, so we read them off the first row.
        """
        rows = self.vms[self.vms["vm_id"] == vm_id]
        if rows.empty:
            return None
        cutoff_s = window_hours * 3600
        window = rows[rows["timestamp_s"] < cutoff_s].sort_values("timestamp_s")
        first = window.iloc[0]
        return VMSeries(
            cpu_pct=window["cpu_pct"].tolist(),
            cores=int(first["cores"]),
            memory_gb=float(first["memory_gb"]),
        )


def load_data(data_dir: Path) -> DataStore:
    """Read both bundled CSVs. Raises (FileNotFoundError / parse errors) if the data
    is missing or malformed — the lifespan catches that and leaves the pod unready."""
    # keep_default_na=False: Namibia's ISO-2 code is "NA", which pandas would otherwise
    # read as a missing value.
    carbon = pd.read_csv(data_dir / CARBON_CSV, keep_default_na=False)
    vms = pd.read_csv(data_dir / VM_SAMPLE_CSV)
    return DataStore(carbon=carbon, vms=vms)
