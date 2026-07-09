# Kubernetes Resource & Carbon Advisor

A small **FastAPI** service that analyzes workload resource usage (CPU over time) and reports:

1. **Waste analysis** — how over-/under-provisioned a workload is versus actual usage (FinOps rightsizing).
2. **Carbon estimate** — the operational CO₂ footprint of the wasted/used compute, using regional grid carbon intensity.

The app is a Week-1 Cloud & DevOps internship project. Its real purpose is the **DevOps lifecycle around it** — Git branch discipline, CI/CD with GitHub Actions, Docker, and observing Kubernetes behavior (scaling, restarts, resource limits) on GKE Autopilot. The service is stateless: both datasets are baked into the image and loaded into memory at startup, so it scales horizontally with zero coordination.

> Status: **Day 3 — containerization.** All three endpoints are live (`GET /health`, `GET /regions`, `POST /analyze`) and the service ships as a multi-stage, non-root Docker image. CI + GKE deploy are next.

## Requirements

- Python 3.12
- `make`, and (for later days) Docker

## Run locally

```bash
make install   # create .venv and install app + dev deps (editable)
make run       # serve on http://localhost:8000 with autoreload
```

Then open the interactive docs at **http://localhost:8000/docs**, or:

```bash
curl -s http://localhost:8000/health
# {"status":"ok","data_loaded":true}

curl -s http://localhost:8000/regions | head -c 200
# [{"code":"AE","name":"United Arab Emirates","gco2_per_kwh":467.5,"year":2024}, ...]
```

`data_loaded` reflects whether the bundled datasets loaded at startup; Kubernetes readiness gates on it so traffic never reaches a pod that failed to load its data.

### `POST /analyze`

Two input modes. **`dataset`** analyzes a bundled VM trace by `vm_id` (provisioning defaults to the VM's own, or override it for a "what-if"); **`inline`** takes your own CPU series and provisioned cores.

```bash
curl -s -X POST http://localhost:8000/analyze \
  -H 'content-type: application/json' \
  -d '{"workload":{"source":"dataset","vm_id":"sample-0000"},"region":"TR"}'
```

```json
{
  "utilization": { "avg_cpu_pct": 0.98, "p95_cpu_pct": 5.87, "max_cpu_pct": 21.05 },
  "provisioning": { "verdict": "over_provisioned", "recommended_cores": 1, "waste_ratio": 0.75 },
  "energy": {
    "wasted_kwh_per_month": 1.8478,
    "assumptions": { "watts_per_core": 0.767, "pue": 1.1, "utilization_model": "linear", "hours_per_month": 730 }
  },
  "carbon": {
    "region": "TR", "grid_intensity_gco2_per_kwh": 474.7, "wasted_kgco2_per_month": 0.8771,
    "note": "Operational energy only; embodied carbon (SCI 'M' term) excluded. Grid intensity is a yearly national average, not real-time."
  }
}
```

The recommendation sizes to **p95 + ~30% headroom** (not the average — sizing to the mean throttles peaks), and the response **echoes every assumption** so the estimate is auditable. The carbon math (`wasted cores → watts → kWh/month → kgCO₂`) lives as pure functions in [`app/services/carbon_calculator.py`](app/services/carbon_calculator.py); coefficients and their sources are in [`app/core/constants.py`](app/core/constants.py) and are env-overridable (e.g. `ADVISOR_PUE`).

## Development

```bash
make lint      # ruff check + ruff format --check (no changes written)
make format    # ruff auto-fix + format
make test      # pytest
make clean     # remove .venv and caches
```

Configuration is env-driven via `pydantic-settings` — every setting is overridable by an `ADVISOR_`-prefixed environment variable (the Kubernetes-native config pattern).

## Data

Two small datasets are **committed under [`app/data/`](app/data/)** and baked into the image
(the app is stateless — no runtime downloads). Each is produced by a one-off script in
[`scripts/`](scripts/); the raw sources (hundreds of GB / a few MB) never enter the repo.

| File | Rows | Source | Producer |
|---|---|---|---|
| `azure_vm_sample.csv` | 80 VMs × 288 readings (24h @ 5-min) | [Azure Public Dataset V2](https://github.com/Azure/AzurePublicDataset) VM CPU traces | `scripts/sample_azure_trace.py` |
| `carbon_intensity.csv` | ~213 countries | [OWID / Ember](https://ourworldindata.org/grapher/carbon-intensity-electricity) yearly grid intensity | `scripts/prepare_carbon_intensity.py` |

Regenerate (needs `pip install pycountry` for the carbon script):

```bash
python scripts/sample_azure_trace.py          # ~7 GB one-time download to ~/.cache/azure-trace/
python scripts/prepare_carbon_intensity.py    # small; downloads the OWID CSV
```

Notes worth knowing (and defending at the check-in):
- **The Azure blob URLs in most tutorials are dead** — the storage account disabled public
  access (HTTP 409). The V2 trace now lives on the repo's GitHub Release `dataset-v2`.
- **V2 is time-partitioned into 195 files of ~3.4h each** (all ~2.6M VMs per slice), so a
  24h window spans ~7 consecutive files, not one. The sampler streams files in order and
  stops as soon as the window is covered.
- `cpu_pct` is the trace's per-5-min **average** utilization; `cores`/`memory_gb` are the
  VM's provisioned values from the `vmtable` join. VM traces stand in for container usage —
  same provisioned-vs-used math, different granularity (see [`docs/next-steps.md`](docs/next-steps.md)).

## Docker

```bash
make build       # docker build -t k8s-carbon-advisor:dev .
make docker-run  # docker run --rm -p 8000:8000 k8s-carbon-advisor:dev
# then: curl -s http://localhost:8000/health
```

The [`Dockerfile`](Dockerfile) is **multi-stage**: a `builder` stage resolves the
pinned dependencies into a venv, and a fresh `runtime` stage copies only that venv
plus the `app/` source — no pip, no compilers, no `tests/`/`scripts/`/`docs/`
(kept out via [`.dockerignore`](.dockerignore)). Why multi-stage: smaller attack
surface and faster image pulls, which shows up as quicker pod startup / HPA
scale-up later. The container runs as a **non-root** user (`uid 999`) and defines a
`HEALTHCHECK` (stdlib, hits `/health`) so `docker ps` shows liveness locally —
in-cluster the Kubernetes probes supersede it.

`WORKDIR` is `/app` and the package lands at `/app/app`, so `config.py`'s relative
`data_dir` (`app/data`) resolves without any env override; `data_loaded` comes up
`true` on boot.

**Image size: ~327 MB.** pandas 3.0 + numpy are the dominant weight (~110 MB of
deps). Multi-stage plus pruning the runtime venv (dropping pip/wheel, the bundled
pandas/numpy test suites, and debug symbols from the compiled `.so` files) brings
it down from ~436 MB — about a 25% cut. Getting under the original ~300 MB target
would mean either changing the fixed base image (Alpine/distroless) or dropping
`uvicorn[standard]`'s uvloop — both out of scope for Week 1 (see
[`docs/next-steps.md`](docs/next-steps.md)).

## Deploy (GKE)

_Added on `feature/k8s-manifests` + `feature/cd-pipeline` (Day 4)._

## Project docs

Design and planning live in [`docs/context/`](docs/context/); the scope parking lot is [`docs/next-steps.md`](docs/next-steps.md).
