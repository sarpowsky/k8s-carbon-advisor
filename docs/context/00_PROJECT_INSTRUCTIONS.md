# Project Instructions — Kubernetes Resource & Carbon Advisor

> **Purpose of this file:** This is the canonical instruction set for the project. Paste it into a Claude Project / AI assistant context, and keep a copy at `docs/context/` in the repo. Every other context file (`01`–`04`) elaborates on something declared here. If any document contradicts this one, this one wins.

---

## 1. Mission Statement

Build, containerize, and deploy to GKE a small FastAPI service — the **Kubernetes Resource & Carbon Advisor** — that analyzes workload resource usage (CPU/memory over time) and reports:

1. **Waste analysis** — how over- or under-provisioned a workload is relative to actual usage (FinOps rightsizing).
2. **Carbon estimate** — the CO2 footprint of the wasted/used compute, using regional grid carbon intensity.

The point of the exercise is the **DevOps lifecycle around the app**, not the app itself: Git branching discipline, CI/CD automation with GitHub Actions, Docker containerization, and observing real Kubernetes behavior (scaling, restarts, resource limits) on Google Cloud.

The app is deliberately self-referential: it reasons about the same concepts (requests vs. usage, autoscaling, limits) that the deployment exercise teaches. Every infra decision in this project should be explainable in one sentence at the mentor check-in.

## 2. Owner & Situation

- Third-year Computer Engineering student, Week 1 of a Cloud & DevOps internship (GCP / AWS / Huawei Cloud stack).
- Strong on Python / pandas / ML tooling. **Less experienced with Docker, Kubernetes, and CI/CD — bias all explanations and effort toward the infra side.**
- Environment: CachyOS Linux, i3, fish shell, terminal-first. All instructions should be CLI-based, never "click here in the console" unless the console is genuinely the only option (e.g., first-time billing setup).
- Weekly mentor check-in. The deliverable is both a working system **and** the ability to explain it.

## 3. Scope

### In scope (Week 1 MVP)

- FastAPI service with three endpoints: `POST /analyze`, `GET /regions`, `GET /health`.
- Static, bundled data: a sampled subset of the Azure Public Dataset VM CPU traces + Ember/OWID yearly carbon-intensity CSV. No external API calls at runtime.
- Multi-stage Dockerfile, non-root container, image < 300 MB.
- GitHub repo with feature-branch workflow and PRs (self-reviewed).
- GitHub Actions: lint + test on every PR; build + push to Artifact Registry + deploy to GKE on merge to `main`.
- Kubernetes manifests: Deployment (with resource requests/limits and probes), Service, HorizontalPodAutoscaler.
- A short set of documented **observation experiments** on the cluster (pod kill, OOM, HPA under load).

### Explicitly out of scope (do not build in Week 1)

- Real-time carbon data (Electricity Maps API) — noted as a stretch/Week 2 swap.
- Databases, persistence, auth, rate limiting.
- Reading live metrics from the cluster (Prometheus / metrics API ingestion) — the dataset is a stand-in.
- Helm charts, Kustomize overlays, Terraform, GitOps (ArgoCD). Mention them in the check-in as "known next steps," don't build them.
- Embodied carbon (hardware manufacturing footprint). The estimate covers operational energy only — say so honestly in the API response metadata.

Scope creep is the #1 risk of an open-ended week task. When in doubt: ship the boring version, write the fancy version down in `docs/next-steps.md`.

## 4. Tech Stack (fixed, do not relitigate mid-week)

| Layer | Choice |
|---|---|
| Language / framework | Python 3.12, FastAPI, uvicorn |
| Data handling | pandas (load once at startup, keep in memory) |
| Validation / schemas | Pydantic v2 |
| Testing | pytest + httpx `TestClient` |
| Lint / format | ruff (lint **and** format — one tool, one config) |
| Container | Docker, multi-stage build, `python:3.12-slim` base |
| CI/CD | GitHub Actions |
| Registry | GCP Artifact Registry |
| Orchestration | GKE Autopilot (see `01_ARCHITECTURE.md` §7 for the Autopilot-vs-Standard decision) |
| Auth CI → GCP | Workload Identity Federation (no downloaded JSON keys) |

## 5. Working Conventions

### Git

- Default branch: `main`, protected mentally (never commit to it directly, even solo).
- Branch naming: `feature/<thing>`, `fix/<thing>`, `chore/<thing>`, `docs/<thing>`.
  - Planned branches: `feature/api-skeleton`, `feature/data-pipeline`, `feature/carbon-calc`, `feature/dockerfile`, `feature/ci-pipeline`, `feature/k8s-manifests`, `feature/cd-pipeline`.
- Commits: Conventional Commits style — `feat: add /analyze endpoint`, `fix: handle zero-core VMs in sampler`, `ci: cache pip deps`. Small, coherent commits; the history is a demo artifact for the mentor.
- Every branch merges via a PR with a filled-in description: *what*, *why*, *how tested*. Self-review the diff before merging — this is habit-building, treat it seriously.

### Code

- Layout: routes are thin, logic lives in `app/services/`, schemas in `app/models/`. Routes never touch pandas directly.
- Type hints everywhere; Pydantic models on every request/response body.
- Configuration via environment variables through a single `Settings` class (`pydantic-settings`). No magic constants scattered in code — carbon math coefficients live in one clearly documented module.
- Every non-obvious number (TDP per core, PUE, sampling window) gets a comment with its source.

### Docs

- `README.md`: what it does, how to run locally (bare + Docker), how to deploy, example `curl` calls. Written for a stranger, kept current.
- `docs/observations.md`: log of every Kubernetes experiment — what you did, what you expected, what actually happened. This file **is** the mentor demo.

## 6. Definition of Done (Week 1)

All boxes checked = done. Anything else is a bonus.

- [ ] `docker run` locally serves the API; `/docs` (Swagger UI) works; all three endpoints respond correctly.
- [ ] Test suite passes locally and in CI; ruff is clean.
- [ ] GitHub repo has ≥ 5 merged PRs from feature branches with a readable history.
- [ ] CI pipeline is green on `main`: lint → test → build → push image to Artifact Registry.
- [ ] CD applies manifests to GKE on merge; `kubectl get pods` shows the Deployment healthy with 2 replicas.
- [ ] Liveness/readiness probes wired to `/health`; resource requests/limits set and justified.
- [ ] HPA exists and has been observed scaling at least once under synthetic load.
- [ ] `docs/observations.md` contains ≥ 3 documented experiments (pod deletion self-heal, OOMKill from a low memory limit, HPA scale-up/scale-down).
- [ ] You can answer, without notes: *why this dataset, why multi-stage Docker, why requests ≠ limits, why WIF instead of a key file, what the HPA actually measured.*

## 7. How the AI Assistant Should Behave on This Project

- Act agentically: plan → act → review structure → next step. State the plan before non-trivial work.
- Explain **why** infra is shaped the way it is; don't hand over unexplained blobs. The Python/pandas side needs minimal commentary.
- All code delivered as artifacts/files, with the target repo path as a first-line comment, and conversational human-toned comments where logic is non-obvious.
- Shell examples in **fish-compatible** form when interactive (or explicitly marked `bash` for scripts/CI).
- When something breaks, search for how others solved the same error before improvising.
- Guard scope: if a suggestion isn't in §3, it goes to `docs/next-steps.md`, not into the sprint.
