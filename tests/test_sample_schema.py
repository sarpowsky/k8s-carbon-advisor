# tests/test_sample_schema.py
"""Guardrails on the committed Azure sample — the shape the analyzer will rely on.

Not a test of the sampler's network path (that's a one-off script); it validates the
*artifact* that ships in the image: right columns, a full contiguous 24h window per VM,
and values in sane ranges.
"""

from pathlib import Path

import pandas as pd

SAMPLE = Path("app/data/azure_vm_sample.csv")
EXPECTED_READINGS = 24 * 3600 // 300  # 24h at 5-min cadence = 288


def test_sample_schema_and_coverage() -> None:
    df = pd.read_csv(SAMPLE)

    assert list(df.columns) == ["vm_id", "timestamp_s", "cpu_pct", "cores", "memory_gb"]
    assert len(df) < 5 * 1024 * 1024  # rows; the file itself is asserted <5MB by the sampler

    # CPU is a percentage; provisioning is positive.
    assert df["cpu_pct"].between(0, 100).all()
    assert (df["cores"] > 0).all()
    assert (df["memory_gb"] > 0).all()

    # Each VM has exactly one full, contiguous 24h grid of readings.
    grid = set(range(0, 24 * 3600, 300))
    for _vm_id, g in df.groupby("vm_id"):
        assert len(g) == EXPECTED_READINGS
        assert set(g["timestamp_s"]) == grid
        assert g[["cores", "memory_gb"]].nunique().eq(1).all()  # constant per VM
