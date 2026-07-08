# Kubernetes Resource & Carbon Advisor

A small **FastAPI** service that analyzes workload resource usage (CPU over time) and reports:

1. **Waste analysis** — how over-/under-provisioned a workload is versus actual usage (FinOps rightsizing).
2. **Carbon estimate** — the operational CO₂ footprint of the wasted/used compute, using regional grid carbon intensity.

The app is a Week-1 Cloud & DevOps internship project. Its real purpose is the **DevOps lifecycle around it** — Git branch discipline, CI/CD with GitHub Actions, Docker, and observing Kubernetes behavior (scaling, restarts, resource limits) on GKE Autopilot. The service is stateless: both datasets are baked into the image and loaded into memory at startup, so it scales horizontally with zero coordination.

> Status: **Day 1 — skeleton.** `GET /health` is live. `GET /regions` and `POST /analyze` arrive on later branches.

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
# {"status":"ok","data_loaded":false}
```

`data_loaded` becomes `true` once the bundled datasets load at startup (added on `feature/data-pipeline`); Kubernetes readiness will gate on it so traffic never reaches a pod that failed to load its data.

## Development

```bash
make lint      # ruff check + ruff format --check (no changes written)
make format    # ruff auto-fix + format
make test      # pytest
make clean     # remove .venv and caches
```

Configuration is env-driven via `pydantic-settings` — every setting is overridable by an `ADVISOR_`-prefixed environment variable (the Kubernetes-native config pattern).

## Docker

_Added on `feature/dockerfile` (Day 3)._

## Deploy (GKE)

_Added on `feature/k8s-manifests` + `feature/cd-pipeline` (Day 4)._

## Project docs

Design and planning live in [`docs/context/`](docs/context/); the scope parking lot is [`docs/next-steps.md`](docs/next-steps.md).
