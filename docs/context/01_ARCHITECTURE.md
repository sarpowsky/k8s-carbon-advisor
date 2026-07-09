# Architecture — Kubernetes Resource & Carbon Advisor

> Companion to `00_PROJECT_INSTRUCTIONS.md`. This is the technical blueprint: repository layout, runtime design, API contract, carbon methodology, Kubernetes topology, CI/CD pipeline, and a decision log you can defend at the mentor check-in.

---

## 1. System Overview

```
                         ┌────────────────────────── GitHub ──────────────────────────┐
                         │  feature branch → PR → CI (ruff + pytest)                   │
                         │  merge to main  → CD (build → push → deploy)                │
                         └───────────────┬─────────────────────────────────────────────┘
                                         │ OIDC (Workload Identity Federation)
                                         ▼
        ┌────────────────────────── Google Cloud ────────────────────────────┐
        │                                                                     │
        │   Artifact Registry ◄── docker push (image: sha-tagged + latest)    │
        │        │                                                            │
        │        │ image pull                                                 │
        │        ▼                                                            │
        │   GKE Autopilot cluster                                             │
        │   ┌───────────────────────────────────────────────┐                 │
        │   │  Deployment: carbon-advisor (replicas: 2)     │                 │
        │   │   ├── Pod ── FastAPI (uvicorn)                │                 │
        │   │   │           ├── in-memory Azure trace sample│                 │
        │   │   │           └── in-memory carbon CSV        │                 │
        │   │   └── Pod ── (identical)                      │                 │
        │   │  Service (ClusterIP → port-forward for demo)  │                 │
        │   │  HPA (target 60% CPU, min 2, max 5)           │                 │
        │   └───────────────────────────────────────────────┘                 │
        └─────────────────────────────────────────────────────────────────────┘
```

Key property: the app is **stateless**. Both datasets are baked into the image and loaded into memory at startup. No volumes, no DB, no runtime network dependencies. That makes it trivially horizontally scalable — which is exactly what you want when the week's goal is *watching* horizontal scaling.

## 2. Repository Structure

```
k8s-carbon-advisor/
├── app/
│   ├── __init__.py
│   ├── main.py                  # FastAPI app factory, startup event loads data
│   ├── core/
│   │   ├── config.py            # pydantic-settings Settings class (env-driven)
│   │   └── constants.py         # carbon coefficients w/ sources (TDP, PUE)
│   ├── api/
│   │   └── routes/
│   │       ├── analyze.py       # POST /analyze
│   │       ├── regions.py       # GET  /regions
│   │       └── health.py        # GET  /health
│   ├── models/
│   │   └── schemas.py           # Pydantic request/response models
│   ├── services/
│   │   ├── data_loader.py       # reads bundled CSVs → DataFrames (once)
│   │   ├── waste_analyzer.py    # utilization stats, provisioning gap
│   │   └── carbon_calculator.py # kWh + CO2 math
│   └── data/
│       ├── azure_vm_sample.csv      # sampled trace (small, committed)
│       └── carbon_intensity.csv     # Ember/OWID gCO2/kWh by country
├── scripts/
│   └── sample_azure_trace.py    # one-off: full trace → committed sample
├── tests/
│   ├── test_health.py
│   ├── test_regions.py
│   ├── test_analyze.py
│   └── test_carbon_calculator.py   # pure-function unit tests, golden values
├── k8s/
│   ├── deployment.yaml
│   ├── service.yaml
│   └── hpa.yaml
├── .github/
│   └── workflows/
│       ├── ci.yml               # PRs: lint + test
│       └── cd.yml               # main: build → push → deploy
├── docs/
│   ├── context/                 # these context files
│   ├── observations.md          # K8s experiment log (mentor demo material)
│   └── next-steps.md            # scope-creep parking lot
├── Dockerfile
├── .dockerignore
├── pyproject.toml               # deps + ruff config in one place
├── Makefile                     # dev shortcuts: make run/test/lint/build
└── README.md
```

Why this shape: routes/services/models separation is the smallest structure that still demonstrates professional layering. The mentor sees discipline; you avoid the 400-line `main.py` trap. `scripts/` vs `app/` separates one-off data prep from runtime code — the image never ships the sampler or the full dataset.

## 3. API Contract

### `POST /analyze`

Request:
```json
{
  "workload": {
    "source": "dataset",            // "dataset" | "inline"
    "vm_id": "sample-0042",         // when source=dataset
    "samples": null                 // when source=inline: [{"timestamp": "...", "cpu_pct": 12.5}, ...]
  },
  "provisioned": { "cores": 4, "memory_gb": 16 },
  "region": "TR",                   // ISO country code, must exist in /regions
  "window_hours": 24
}
```

Response:
```json
{
  "utilization": {
    "avg_cpu_pct": 11.2,
    "p95_cpu_pct": 34.0,
    "max_cpu_pct": 61.5
  },
  "provisioning": {
    "verdict": "over_provisioned",       // over | under | right_sized
    "recommended_cores": 2,              // p95-based headroom rule
    "waste_ratio": 0.44
  },
  "energy": {
    "wasted_kwh_per_month": 12.4,
    "assumptions": { "watts_per_core": 4.2, "pue": 1.1, "utilization_model": "linear" }
  },
  "carbon": {
    "region": "TR",
    "grid_intensity_gco2_per_kwh": 414,
    "wasted_kgco2_per_month": 5.13,
    "note": "Operational energy only; embodied carbon excluded."
  }
}
```

Design choices worth defending:
- **Two input modes** (`dataset` / `inline`) — demos work with zero client effort, but the API is genuinely usable with real metrics later.
- **p95, not average, drives the recommendation** — sizing to the average causes throttling under peaks; this mirrors how VPA/Goldilocks think.
- **Assumptions echoed in the response** — an estimator that hides its assumptions is a toy. This is your strongest credibility move in the check-in.

### `GET /regions`
Returns `[{ "code": "TR", "name": "Türkiye", "gco2_per_kwh": 414, "year": 2024 }, ...]` straight from the carbon CSV.

### `GET /health`
Returns `{"status": "ok", "data_loaded": true}`. `data_loaded` matters: readiness should fail if startup data loading failed, so Kubernetes never routes traffic to a broken pod. This one field turns a boilerplate endpoint into a probe worth talking about.

## 4. Carbon Estimation Methodology

The chain, kept in `carbon_calculator.py` as small pure functions (easy to unit test with golden values):

```
wasted_cores      = provisioned_cores − recommended_cores
wasted_watts      = wasted_cores × WATTS_PER_CORE × PUE
wasted_kwh/month  = wasted_watts × 730h / 1000
wasted_kgCO2/mo   = wasted_kwh × grid_intensity(region) / 1000
```

Coefficient sources (pin these in `constants.py` comments — full citations in `04_DATASETS_AND_REFERENCES.md`):
- `WATTS_PER_CORE`: Cloud Carbon Footprint project's per-vCPU min/max wattage coefficients (industry-standard open methodology). A linear interpolation between idle and max by utilization is the honest middle ground.
- `PUE`: ~1.1 for hyperscaler datacenters (Google publishes fleet PUE); make it configurable.
- Grid intensity: Ember/OWID yearly gCO2/kWh per country.

Known simplifications to state, not hide: yearly-average grid intensity (not real-time), operational energy only, linear power model, VM-level (not container-level) traces as proxy.

## 5. Runtime Design Decisions

| Decision | Choice | Why |
|---|---|---|
| Data loading | Once at startup, module-level DataFrames via FastAPI lifespan | Dataset is small and read-only; avoids per-request I/O; keeps pods stateless |
| Server | uvicorn, 1 worker per container | Scale with replicas, not in-process workers — lets the HPA do the scaling, which is the point of the week |
| Config | `pydantic-settings`, everything overridable by env var | The K8s-native config pattern; lets you demo changing PUE via Deployment env without a rebuild |
| Errors | 422 from Pydantic validation, 404 unknown region/vm_id, structured error bodies | Cheap professionalism |

## 6. Dockerfile Strategy

Multi-stage:
1. **builder** stage: `python:3.12-slim`, install deps into a venv (or `pip install --prefix`).
2. **runtime** stage: fresh `python:3.12-slim`, copy the venv + `app/` only. No build tools, no scripts/, no tests/.

Non-negotiables: non-root `USER`, `.dockerignore` (excludes `.git`, `tests/`, `docs/`, raw data), pinned dependency versions, `HEALTHCHECK` optional (K8s probes supersede it, but it helps local `docker ps`). Target < 300 MB; slim + pandas lands around 250 MB.

Why multi-stage when a single stage would work: smaller attack surface, smaller pull times (faster pod startup → visibly faster HPA scale-up — you can literally measure this in your observation log), and it's the pattern every real team uses.

## 7. Kubernetes Topology

### GKE mode: **Autopilot** (decision)

- Pros: no node management, per-pod billing, resource requests are enforced/normalized (which *teaches* you to set them), free-tier cluster management credit typically covers one cluster.
- Cons: you can't inspect nodes, slightly slower first scale-up (node provisioning behind the scenes).
- Standard with a small node pool (e.g., 2× `e2-small`) is the fallback if you specifically want to see node-level behavior; note it in `docs/next-steps.md`. Verify current GKE free-tier terms before creating the cluster — pricing details change.

### Manifests

**deployment.yaml** — the centerpiece:
- `replicas: 2` (so pod-kill self-healing is visible without downtime)
- Resource requests/limits — dogfooding the app's own subject:
  - requests: `cpu: 250m`, `memory: 256Mi`
  - limits: `cpu: 500m`, `memory: 512Mi`
  - Be ready to explain: requests = scheduling guarantee, limits = ceiling; CPU limit throttles, memory limit OOMKills. You will demonstrate the OOMKill on purpose (experiment #2).
- `readinessProbe` + `livenessProbe` → `GET /health`, with a sane `initialDelaySeconds` (~5s; pandas load is fast but nonzero).
- Image referenced by **immutable SHA tag**, patched by CD — never `:latest` in the manifest (silent-drift trap).

**service.yaml** — `ClusterIP` + `kubectl port-forward` for demos (free). A `LoadBalancer` costs real money idle; if you want a public URL for the check-in, create it that morning, delete it after.

**hpa.yaml** — `minReplicas: 2`, `maxReplicas: 5`, target CPU utilization 60% *of requests*. GKE ships metrics-server, so this works out of the box. Load-test with `hey` or `k6` against `/analyze` (it does real pandas work per request, so it actually burns CPU — convenient).

## 8. CI/CD Pipeline

### `ci.yml` — on every PR and push to `main`
```
checkout → setup-python (cached pip) → ruff check + ruff format --check → pytest
```
Fast (< 1 min), no cloud credentials, no image build. PRs should fail cheap and early.

### `cd.yml` — on push to `main` only
```
checkout
→ auth to GCP via google-github-actions/auth (Workload Identity Federation, OIDC)
→ configure docker for Artifact Registry
→ docker build (tag: $GITHUB_SHA and latest)
→ docker push
→ get-gke-credentials
→ kubectl set image deployment/carbon-advisor app=<registry>/<image>:$GITHUB_SHA
→ kubectl rollout status deployment/carbon-advisor --timeout=120s
```

Why WIF and not a downloaded service-account JSON key: keys are long-lived secrets that leak; WIF exchanges GitHub's short-lived OIDC token for GCP credentials with zero stored secrets. It's ~30 minutes of one-time setup (workload identity pool + provider + SA with `artifactregistry.writer` and `container.developer` roles) and it's the single most "professional" thing in the whole pipeline. Fallback if it fights you on day 4: a JSON key in GitHub Secrets, with a written TODO acknowledging it's the inferior pattern.

Why `kubectl set image` + `rollout status` instead of `kubectl apply -f k8s/`: it makes deploys atomic per-image, keeps manifests declarative in git while the image tag stays dynamic, and `rollout status` makes the pipeline actually fail if the new pods crash-loop — a green pipeline should mean a healthy deployment, not just a successful push.

## 9. Observation Experiments (the week's real deliverable)

Logged in `docs/observations.md`, each as *hypothesis → action → observation*:

1. **Self-healing**: `kubectl delete pod <one>` → watch the ReplicaSet recreate it; time it; confirm zero downtime via a curl loop through the Service.
2. **OOMKill**: temporarily set memory limit to 64Mi → pod enters `OOMKilled` / `CrashLoopBackOff` → read it in `kubectl describe pod` and `kubectl get events`. Revert.
3. **HPA under load**: `hey -z 2m -c 50` against `/analyze` → watch `kubectl get hpa -w` climb past 60% and add replicas; then watch the ~5-min scale-down stabilization window afterward (ask yourself why the delay exists — flapping prevention).
4. *(Stretch)* **Rolling update**: push a trivial change, watch `kubectl rollout status` replace pods one at a time; note `maxSurge`/`maxUnavailable` defaults.

## 10. Decision Log (one-liners for the check-in)

| Question the mentor may ask | Your answer |
|---|---|
| Why FastAPI? | Async, typed, free OpenAPI docs — instant demo UI at `/docs` |
| Why bake data into the image? | Stateless pods scale horizontally with zero coordination; the dataset is small and read-only |
| Why Autopilot? | Week 1 goal is workload behavior, not node ops; per-pod billing keeps cost near zero |
| Why requests ≠ limits? | Requests schedule, limits cap; gap = burst headroom — the same gap the app itself measures |
| Why p95 for rightsizing? | Sizing to average throttles peaks; p95 + headroom is how real autoscalers/VPA reason |
| Why WIF? | No stored long-lived secrets; OIDC token exchange is current best practice for CI → cloud auth |
| Why SHA image tags? | `:latest` is mutable → silent drift, impossible rollbacks; SHA tags are immutable and traceable |
