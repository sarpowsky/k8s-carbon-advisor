#!/usr/bin/env python3
# scripts/sample_azure_trace.py
"""One-off: turn the Azure Public Dataset V2 VM traces into a small committed sample.

Why this exists (the reproducibility story): the raw V2 trace is ~235 GB across 195
CPU-reading files. We never commit that, and the image never ships it. This script
downloads only the files a 24h window needs, samples ~80 VMs that have a full contiguous
24h of readings, joins their provisioned core/memory from the vmtable, and writes a
<5 MB CSV to app/data/. Re-running it reproduces the sample.

Dataset logistics note (important, and 2024+ reality):
- The blob-storage URLs printed in the Azure repo README are dead — the storage account
  turned off public access (HTTP 409). The dataset now lives on the repo's GitHub Release
  tagged `dataset-v2`; this script points there.
- V2 splits the 30-day trace into 195 CPU-reading files of ~3.4h each, and each file
  covers *all* ~2.6M VMs for its slice. So a 24h window spans ~7 consecutive files, not
  one. The read loop below streams files in order and stops the moment the accumulated
  timestamps cross the requested window.

Schema (from the release `schema.csv`, no header rows in the data):
  vmtable.csv.gz          : vm_id, sub_id, dep_id, ts_created, ts_deleted, max_cpu,
                            avg_cpu, p95_max_cpu, category, core_bucket, mem_gb_bucket
  vm_cpu_readings-*.csv.gz : timestamp_s, vm_id, min_cpu, max_cpu, avg_cpu   (cpu in %)

Sampling strategy (kept memory-bounded — the raw files hold millions of VMs):
  1. Read the first file's t=0 block to get the VMs alive at trace start ("starters").
  2. Take a seeded random candidate pool from the starters and track *only* those.
  3. Stream files in time order, collecting each candidate's (timestamp -> avg cpu) map
     until the window is covered.
  4. A candidate "qualifies" if it has the full contiguous grid of readings (288 points
     for a 24h/5-min window). Randomly pick --num-vms of the qualified.
  5. Scan the vmtable once for those VMs' provisioned cores/memory (drop any whose bucket
     isn't a plain integer). Emit friendly ids (sample-0000, ...) so the API contract and
     the committed file stay clean and small.
"""

from __future__ import annotations

import argparse
import gzip
import random
import sys
import urllib.request
from pathlib import Path

RELEASE_BASE = "https://github.com/Azure/AzurePublicDataset/releases/download/dataset-v2"
VMTABLE_URL = f"{RELEASE_BASE}/trace_data_vmtable_vmtable.csv.gz"
READINGS_URL = RELEASE_BASE + "/trace_data_vm_cpu_readings_vm_cpu_readings-file-{n}-of-195.csv.gz"
N_FILES = 195  # total CPU-reading files in the V2 trace

# Column indices in the (headerless) CSVs.
R_TS, R_VM, R_AVG = 0, 1, 4  # readings: timestamp, vm id, avg cpu %
V_VM, V_CORES, V_MEM = 0, 9, 10  # vmtable: vm id, core bucket, memory(GB) bucket


def _dest(cache: Path, url: str) -> Path:
    return cache / url.rsplit("/", 1)[1]


def ensure_file(url: str, cache: Path) -> Path:
    """Download `url` into `cache` unless a complete copy is already there.

    Completeness is checked against the server's Content-Length so a half-downloaded
    file from an interrupted run is re-fetched rather than silently trusted.
    """
    dest = _dest(cache, url)
    remote = None
    try:
        with urllib.request.urlopen(  # noqa: S310 - fixed https GitHub release host
            urllib.request.Request(url, method="HEAD")
        ) as r:
            remote = int(r.headers["Content-Length"])
    except Exception:  # noqa: BLE001 - HEAD is best-effort; fall back to skip-if-present
        remote = None

    if dest.exists() and (remote is None or dest.stat().st_size == remote):
        return dest

    print(f"  downloading {dest.name} ...", flush=True)
    part = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url) as r, part.open("wb") as f:  # noqa: S310
        while chunk := r.read(1 << 20):
            f.write(chunk)
    part.rename(dest)
    return dest


def rows(path: Path):
    """Yield split fields from a gzipped, headerless CSV. Fields are comma-free
    (base64 hashes use +/=, never commas), so a plain split is safe and fast."""
    with gzip.open(path, "rt") as f:
        for line in f:
            yield line.rstrip("\n").split(",")


def collect_starters(first_file: Path) -> list[str]:
    """VM ids present at timestamp 0 — the pool of VMs that could have a full window."""
    starters = []
    for r in rows(first_file):
        if int(r[R_TS]) != 0:
            break  # file is time-ordered; the t=0 block is a contiguous prefix
        starters.append(r[R_VM])
    return starters


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--window-hours", type=int, default=24)
    p.add_argument("--interval-seconds", type=int, default=300, help="trace sampling period")
    p.add_argument("--num-vms", type=int, default=80)
    p.add_argument("--candidate-pool", type=int, default=8000, help="starters tracked for coverage")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--cache-dir", type=Path, default=Path.home() / ".cache" / "azure-trace")
    p.add_argument("--out", type=Path, default=Path("app/data/azure_vm_sample.csv"))
    args = p.parse_args()

    args.cache_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(args.seed)
    window_s = args.window_hours * 3600
    grid = frozenset(range(0, window_s, args.interval_seconds))  # expected timestamps
    print(f"Window: {args.window_hours}h -> {len(grid)} readings/VM expected")

    # 1-2. Candidate pool from the VMs alive at t=0.
    f1 = ensure_file(READINGS_URL.format(n=1), args.cache_dir)
    starters = collect_starters(f1)
    pool = set(rng.sample(starters, min(args.candidate_pool, len(starters))))
    print(f"Starters at t=0: {len(starters)}; tracking {len(pool)} candidates")

    # 3. Stream files in order, collecting each candidate's timestamp->avg map.
    series: dict[str, dict[int, float]] = {vm: {} for vm in pool}
    for n in range(1, N_FILES + 1):
        path = f1 if n == 1 else ensure_file(READINGS_URL.format(n=n), args.cache_dir)
        done = False
        for r in rows(path):
            ts = int(r[R_TS])
            if ts >= window_s:
                done = True
                break
            vm = r[R_VM]
            s = series.get(vm)
            if s is not None:
                s[ts] = float(r[R_AVG])
        print(f"  file {n}: last ts {ts} ({ts / 3600:.1f}h)", flush=True)
        if done:
            break

    # 4. Qualify (full contiguous window) and pick the sample (+buffer for vmtable drops).
    qualified = [vm for vm, s in series.items() if grid.issubset(s.keys())]
    print(f"Qualified (full {args.window_hours}h): {len(qualified)}")
    if len(qualified) < args.num_vms:
        print(f"WARNING: only {len(qualified)} VMs have a full window", file=sys.stderr)
    take = min(len(qualified), args.num_vms + 20)
    picked = set(rng.sample(qualified, take))

    # 5. Provisioned cores/memory from the vmtable (one scan; drop non-integer buckets).
    vmtable = ensure_file(VMTABLE_URL, args.cache_dir)
    meta: dict[str, tuple[int, int]] = {}
    for r in rows(vmtable):
        vm = r[V_VM]
        if vm in picked:
            try:
                meta[vm] = (int(r[V_CORES]), int(r[V_MEM]))
            except ValueError:
                continue  # bucketed as a range (e.g. ">24") — skip for a clean sample
            if len(meta) == len(picked):
                break

    final = sorted(vm for vm in picked if vm in meta)[: args.num_vms]
    print(f"Final sample: {len(final)} VMs")

    # Emit friendly ids; long format is easy for pandas groupby(vm_id) later.
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w") as out:
        out.write("vm_id,timestamp_s,cpu_pct,cores,memory_gb\n")
        for i, vm in enumerate(final):
            name = f"sample-{i:04d}"
            cores, mem = meta[vm]
            for ts in sorted(series[vm]):
                if ts in grid:
                    out.write(f"{name},{ts},{series[vm][ts]:.4f},{cores},{mem}\n")

    size_mb = args.out.stat().st_size / (1 << 20)
    print(f"Wrote {args.out} ({size_mb:.2f} MB)")
    if size_mb >= 5:
        print("ERROR: sample exceeds the 5 MB commit budget", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
