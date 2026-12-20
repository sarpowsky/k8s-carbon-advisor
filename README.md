# Kubernetes Resource & Carbon Advisor

[![CI](https://github.com/sarpowsky/k8s-carbon-advisor/actions/workflows/ci.yml/badge.svg)](https://github.com/sarpowsky/k8s-carbon-advisor/actions/workflows/ci.yml)
[![CD](https://github.com/sarpowsky/k8s-carbon-advisor/actions/workflows/cd.yml/badge.svg)](https://github.com/sarpowsky/k8s-carbon-advisor/actions/workflows/cd.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![Deploy: GKE Autopilot](https://img.shields.io/badge/deploy-GKE%20Autopilot-4285F4)

A small **FastAPI** service that analyzes workload resource usage (CPU over time) and reports:

1. **Waste analysis** — how over-/under-provisioned a workload is versus actual usage (FinOps rightsizing).
2. **Carbon estimate** — the operational CO₂ footprint of the wasted/used compute, using regional grid carbon intensity.

The app is a Week-1 Cloud & DevOps internship project. Its real purpose is the **DevOps lifecycle around it** — Git branch discipline, CI/CD with GitHub Actions, Docker, and observing Kubernetes behavior (scaling, restarts, resource limits) on GKE Autopilot. The service is stateless: both datasets are baked into the image and loaded into memory at startup, so it scales horizontally with zero coordination.

**Architecture at a glance:** FastAPI (uvicorn, one worker per pod) → stateless pods → a GKE
Autopilot Deployment behind a ClusterIP, fronted by an HPA. CI (ruff + pytest + a no-push image
build) gates every PR; CD (Workload Identity Federation → build → push → `kubectl rollout`)
ships every merge to `main`. Full design rationale is in [`docs/context/`](docs/context/) and the
one-line decision log is [`01_ARCHITECTURE.md` §10](docs/context/01_ARCHITECTURE.md).

> Status: **Week 1 complete.** All three endpoints live (`GET /health`, `GET /regions`, `POST /analyze`), shipped as a multi-stage non-root image, CI green on every PR, and CD auto-deploying to GKE Autopilot on merge to `main`. Observed Kubernetes behavior (self-heal, OOMKill, HPA scaling) is logged in [`docs/observations.md`](docs/observations.md).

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

Or **inline** mode — bring your own CPU series and provisioned size:

```bash
curl -s -X POST http://localhost:8000/analyze \
  -H 'content-type: application/json' \
  -d '{"workload":{"source":"inline","samples":[{"cpu_pct":12.5},{"cpu_pct":8.0},{"cpu_pct":31.2}]},
       "provisioned":{"cores":4,"memory_gb":16},"region":"DE"}'
```

**Payload shapes at a glance** (`region` is always an ISO country code that exists in `/regions`):

| Mode | Body |
|---|---|
| `dataset` | `{"workload":{"source":"dataset","vm_id":"sample-0000"},"region":"TR"}` — provisioning is read from the VM's own row; add a `"provisioned"` block to override it for a what-if. |
| `inline` | `{"workload":{"source":"inline","samples":[{"cpu_pct":…}, …]},"provisioned":{"cores":4,"memory_gb":16},"region":"DE"}` — `samples` replaces `vm_id`, and `provisioned` is **required**. |

The one gotcha: `inline` uses `samples` (a list of `{"cpu_pct": …}`), `dataset` uses `vm_id` — never both.

```json
{
  "utilization": { "avg_cpu_pct": 0.98, "p95_cpu_pct": 5.87, "max_cpu_pct": 21.05 },
  "provisioning": { "verdict": "over_provisioned", "recommended_cores": 1, "waste_ratio": 0.75 },
  "energy": {
    "wasted_kwh_per_month": 1.8478,
    "assumptions": { "watts_per_core": 0.767, "pue": 1.1, "utilization_model": "linear", "hours_per_month": 730 }
  },
  "carbon": {
    "region": "TR", "grid_intensity_gco2_per_kwh": 474.7, "source": "yearly_average",
    "updated_at": null, "is_estimated": null, "wasted_kgco2_per_month": 0.8771,
    "note": "Operational energy only; embodied carbon (SCI 'M' term) excluded. Grid intensity is a yearly national average, not real-time."
  }
}
```

The recommendation sizes to **p95 + ~30% headroom** (not the average — sizing to the mean throttles peaks), and the response **echoes every assumption** so the estimate is auditable. The carbon math (`wasted cores → watts → kWh/month → kgCO₂`) lives as pure functions in [`app/services/carbon_calculator.py`](app/services/carbon_calculator.py); coefficients and their sources are in [`app/core/constants.py`](app/core/constants.py) and are env-overridable (e.g. `ADVISOR_PUE`).

### `GET /forecast/{region}`

Carbon-aware scheduling: given the next ~24 h of forecast grid intensity, the cleanest contiguous window to run a job of `duration_hours` — and how that compares to starting now.

```bash
curl -s 'http://localhost:8000/forecast/TR?duration_hours=6&energy_kwh=40'
```

| Query param | Default | Purpose |
|---|---|---|
| `duration_hours` | `1` | How long the job runs. `1 … ADVISOR_FORECAST_MAX_DURATION_H`; outside that ⇒ 422. |
| `energy_kwh` | *(unset)* | Optional job energy. Supplied, each window is also priced in kgCO₂ and the saving comes back as `kgco2_saved`. |

```json
{
  "region": "TR", "zone": "TR", "duration_hours": 6, "horizon_hours": 25,
  "source": "live", "updated_at": "2026-08-14T12:20:48.288Z",
  "start_now": { "start": "2026-08-14T12:00:00Z", "end": "2026-08-14T18:00:00Z", "mean_gco2_per_kwh": 328.67, "kgco2": 13.1467 },
  "best":      { "start": "2026-08-14T13:00:00Z", "end": "2026-08-14T19:00:00Z", "mean_gco2_per_kwh": 327.5,  "kgco2": 13.1 },
  "defer_hours": 1, "saving_pct": 0.35, "kgco2_saved": 0.0467,
  "note": "Grid intensities are Electricity Maps forecasts: modelled, not measured. All timestamps are UTC. …"
}
```

That is a real response, and the number is deliberately unflattering: **the Turkish grid is nearly flat** (a 1.18× spread over 24 h), so shifting a job buys ~0.4–2%, not the double-digit savings the topic usually promises. On the recorded forecast, 03:00 — the hour "defer it to the small hours" folk wisdom names — is the *dirtiest* of the 25. The same code on a hydro/wind-heavy grid would find far more; reporting what's actually there is the point. Rationale and the measurements: [`docs/design-notes/carbon-aware-scheduling.md`](docs/design-notes/carbon-aware-scheduling.md).

**This endpoint can be unavailable, and `/analyze` cannot.** `/analyze` has the yearly-average CSV as a floor; a forecast has no offline equivalent, so rather than invent a flat curve it returns **503 with a machine-readable `reason`** (`live_forecast_disabled`, `upstream_unavailable`, `horizon_too_short`). Practical consequence: **with no token — the default, and what CI runs — `/forecast` always 503s** while `/analyze` keeps returning 200 exactly as before.

## Development

```bash
make lint      # ruff check + ruff format --check (no changes written)
make format    # ruff auto-fix + format
make test      # pytest
make clean     # remove .venv and caches
```

Configuration is env-driven via `pydantic-settings` — every setting is overridable by an `ADVISOR_`-prefixed environment variable (the Kubernetes-native config pattern).

### Real-time grid intensity (optional)

By default `/analyze` uses the bundled **yearly national average** from `carbon_intensity.csv`. Supply an [Electricity Maps](https://portal.electricitymaps.com/) API token and it upgrades to a **live reading**, cached per zone; the same token is what enables `GET /forecast/{region}`. The live path is strictly additive: with no token — the default, and what CI runs — `/analyze` behaves exactly as before and makes no outbound requests.

| Variable | Default | Purpose |
|---|---|---|
| `ADVISOR_ELECTRICITY_MAPS_TOKEN` | *(unset)* | API token. Unset ⇒ live path disabled. Supply via a K8s Secret; never commit it. |
| `ADVISOR_ELECTRICITY_MAPS_BASE_URL` | `https://api.electricitymaps.com/v4` | Versioned base URL. Configurable so a future version bump is an env var, not a release. |
| `ADVISOR_CARBON_INTENSITY_TTL_S` | `1800` | Cache TTL. Upstream refreshes hourly; the free tier allows 50 req/h. |
| `ADVISOR_ELECTRICITY_MAPS_TIMEOUT_S` | `3.0` | Per-attempt cap. No retry — the CSV fallback *is* the retry path. |
| `ADVISOR_ELECTRICITY_MAPS_ZONES` | *(empty)* | Optional zone allowlist. The free tier entitles **one** zone; set it to avoid spending a round trip earning a 403 for the rest. |
| `ADVISOR_FORECAST_TTL_S` | `1800` | Cache TTL for `/forecast`. Separate from the reading TTL so the two can be tuned apart. |
| `ADVISOR_FORECAST_MAX_DURATION_H` | `24` | Upper bound on `?duration_hours=`. Upstream serves ~24 h, and a window longer than the horizon can't be answered. |

Every response says where its number came from — `carbon.source` is `live`, `live_stale` (last good reading, refresh failing), or `yearly_average` — and the `note` tracks it. **The upstream can never fail an `/analyze` request:** a missing token, bad key, un-entitled zone, quota exhaustion, timeout or malformed payload all fall back to the yearly average and return 200. Design rationale: [`docs/design-notes/electricity-maps.md`](docs/design-notes/electricity-maps.md).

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
scale-up later. The container runs as a **non-root** user (`uid 10001`, pinned
*numerically* so Kubernetes' `runAsNonRoot` admission check can verify it without
reading `/etc/passwd` — a name-only `USER` fails admission; see
[`docs/observations.md`](docs/observations.md) incident A) and defines a `HEALTHCHECK`
(stdlib, hits `/health`) so `docker ps` shows liveness locally — in-cluster the
Kubernetes probes supersede it.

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

The service runs on **GKE Autopilot** (`europe-west3`). Deployment is fully automated: a merge
to `main` triggers [`cd.yml`](.github/workflows/cd.yml), which authenticates to GCP via
**Workload Identity Federation** (OIDC — no stored key files), builds and pushes the image to
Artifact Registry tagged with the commit SHA, then rolls the Deployment and **blocks on
`kubectl rollout status`** — so a crash-looping release fails the pipeline instead of going
live. The manifest pins an immutable `:<git-sha>` (never `:latest`), so what's deployed is
always traceable to a commit and rollbacks are exact.

Manifests live in [`k8s/`](k8s/):

| File | What / why |
|---|---|
| [`deployment.yaml`](k8s/deployment.yaml) | 2 replicas; requests `250m`/`256Mi`, limits `500m`/`512Mi` — the gap **is** the burst headroom the app measures for others; readiness + liveness both hit `/health`. |
| [`service.yaml`](k8s/service.yaml) | `ClusterIP` on purpose — a `LoadBalancer` bills a public IP even while idle; demos reach it via port-forward. |
| [`hpa.yaml`](k8s/hpa.yaml) | min 2 / max 5, target 60 % CPU **of the request** (250m, not the 500m limit). |

The Deployment reads an optional `electricity-maps` Secret (`secretKeyRef`, `optional: true`)
and pins `ADVISOR_ELECTRICITY_MAPS_ZONES=TR`. Create it out-of-band per
[`docs/gcp-setup.md`](docs/gcp-setup.md) §6a; CD never applies manifests, so the deploy pipeline
stays credential-free WIF. With a **valid** Secret present, `/analyze` returns `source: "live"`
for `TR` and `/forecast` returns 200; without it — or after a cluster recreate, since the Secret
does not survive deletion — pods still start healthy and degrade to CSV yearly averages /
`/forecast` 503 `live_forecast_disabled` (`optional: true` means a missing Secret never blocks
startup; verify behavior via the `source` field, not just pod status). An expired/revoked token
degrades the same way, with `/forecast` reporting `upstream_unavailable`; rotate it in the portal
and re-run §6a (see the verification log in [`docs/observations.md`](docs/observations.md)).

Reach the running service without a public IP:

```bash
kubectl port-forward svc/carbon-advisor 8080:80
curl -s http://localhost:8080/health
```

**One-time cloud setup** (project, Artifact Registry, Autopilot cluster, WIF) is fully scripted
in [`docs/gcp-setup.md`](docs/gcp-setup.md). To **recreate from scratch** — the cluster is torn
down as the Day-5 cost-hygiene default, and standing it back up in minutes is itself a flex —
re-run that doc's step 4 (create the cluster), §6a (recreate the Electricity Maps Secret) and its
§6b bootstrap apply (which renders the manifest's placeholder image to the real registry path for
the first deploy); after that, every push to `main` keeps the Deployment current via CD.

Kubernetes behavior under failure and load (self-heal, OOMKill, HPA scaling) is documented with
real `kubectl` output in [`docs/observations.md`](docs/observations.md).

## Project docs

Design and planning live in [`docs/context/`](docs/context/); the scope parking lot is [`docs/next-steps.md`](docs/next-steps.md).

Architecture diagrams (SVG, self-contained): [system architecture](docs/diagrams/01-system-architecture.svg) · [Kubernetes runtime topology](docs/diagrams/02-kubernetes-topology.svg) · [CI/CD delivery pipeline](docs/diagrams/03-cicd-pipeline.svg).
