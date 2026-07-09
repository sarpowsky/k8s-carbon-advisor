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
class DataStore:
    carbon: pd.DataFrame
    vms: pd.DataFrame

    def regions(self) -> list[dict]:
        """Carbon lookup as plain dicts (RegionResponse shape), sorted by name."""
        return self.carbon.sort_values("name").to_dict(orient="records")


def load_data(data_dir: Path) -> DataStore:
    """Read both bundled CSVs. Raises (FileNotFoundError / parse errors) if the data
    is missing or malformed — the lifespan catches that and leaves the pod unready."""
    # keep_default_na=False: Namibia's ISO-2 code is "NA", which pandas would otherwise
    # read as a missing value.
    carbon = pd.read_csv(data_dir / CARBON_CSV, keep_default_na=False)
    vms = pd.read_csv(data_dir / VM_SAMPLE_CSV)
    return DataStore(carbon=carbon, vms=vms)
