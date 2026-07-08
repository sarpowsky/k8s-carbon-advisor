# Development Plan — Week 1

> Execution schedule for the scope defined in `00_PROJECT_INSTRUCTIONS.md`. Five working days, one theme per day, each day ends in a merged PR and a working state. If a day slips, cut from its stretch items — never from the next day's core.

---

## Day Map

| Day | Theme | Branches | End-of-day state |
|---|---|---|---|
| 1 | Skeleton + data | `feature/api-skeleton`, `feature/data-pipeline` | API runs locally, real data loaded, `/health` + `/regions` live |
| 2 | Core logic + tests | `feature/carbon-calc` | `/analyze` works end-to-end, test suite green |
| 3 | Docker + CI | `feature/dockerfile`, `feature/ci-pipeline` | `docker run` works, CI green on PRs |
| 4 | GCP + CD | `feature/k8s-manifests`, `feature/cd-pipeline` | Merge to main → auto-deploys to GKE |
| 5 | Observe + demo prep | `docs/observations` | Experiments logged, demo rehearsed |

---

## Day 1 — Repo, skeleton, data

**Morning: scaffold (`feature/api-skeleton`)**
- Init repo, `pyproject.toml` (fastapi, uvicorn, pandas, pydantic-settings; dev: pytest, httpx, ruff), Makefile, README stub, `.gitignore`.
- App factory in `main.py` with lifespan hook; `/health` route; empty `services/` and `models/` per the tree in `01_ARCHITECTURE.md` §2.
- First PR: tiny, proves the workflow. Merge it before lunch.

**Afternoon: data (`feature/data-pipeline`)**
- Write `scripts/sample_azure_trace.py`: download **one** Azure trace CPU-readings file (never the full dataset), sample ~50–100 VM IDs with full 24h windows, join core count / memory from `vmtable`, write `app/data/azure_vm_sample.csv` (target: < 5 MB so committing it is fine).
- Download the Ember/OWID carbon-intensity CSV, trim to `code,name,gco2_per_kwh,year`, save as `app/data/carbon_intensity.csv`.
- `data_loader.py` loads both at startup; wire `/regions` to the carbon frame; `/health` reports `data_loaded`.

**Acceptance:** `make run` → `/docs` shows 2 working endpoints; sampled CSVs committed; 2 PRs merged.
**Stretch:** unit test for the sampler's output schema.

## Day 2 — Analyzer + carbon calculator

**Branch: `feature/carbon-calc`**
- `waste_analyzer.py`: given a usage series + provisioned cores → avg/p95/max utilization, verdict (thresholds: p95 < 40% ⇒ over, p95 > 90% ⇒ under, else right-sized), recommended cores = smallest count keeping p95 ≤ 70%.
- `carbon_calculator.py`: the four-step chain from `01_ARCHITECTURE.md` §4, as pure functions. Coefficients in `core/constants.py` with source comments.
- Pydantic schemas for the full `/analyze` contract; wire the route (both `dataset` and `inline` modes); 404 on unknown region/vm.
- Tests: golden-value tests on the calculator (hand-compute one case on paper first — that hand calculation is also mentor-demo material), endpoint tests via `TestClient`, edge cases (empty samples, unknown region, under-provisioned path).

**Acceptance:** full `/analyze` round-trip with the response shape from the architecture doc; `make test` and `make lint` green.
**Stretch:** verdict boundary property tests.

## Day 3 — Containerize + CI

**Morning (`feature/dockerfile`):** multi-stage Dockerfile per `01_ARCHITECTURE.md` §6, `.dockerignore`, non-root user. Verify: `docker build`, `docker run -p 8000:8000`, hit `/analyze` from the host, check image size (`docker images` — expect ~250 MB).

**Afternoon (`feature/ci-pipeline`):** `ci.yml` — checkout, setup-python with pip cache, `ruff check` + `ruff format --check`, `pytest`. Open a PR and watch it run **on the PR itself**; break a test on purpose once to see red, fix, see green. Knowing what failure looks like before day 4 saves you debugging CD and CI simultaneously.

**Acceptance:** local container fully functional; CI required-green on PRs.
**Stretch:** add `docker build` (no push) to CI so Dockerfile breakage is caught pre-merge.

## Day 4 — GCP, GKE, CD (the heavy day — start early)

**Morning: cloud plumbing (one-time, done from the terminal with `gcloud`)**
1. Project + billing check; enable APIs: `artifactregistry.googleapis.com`, `container.googleapis.com`, `iamcredentials.googleapis.com`.
2. Artifact Registry: one Docker repo in your region (e.g. `europe-west1`).
3. GKE Autopilot cluster in the same region (creation takes ~5–10 min — kick it off, then do step 4 while waiting).
4. Workload Identity Federation: identity pool + GitHub OIDC provider + deploy service account with `roles/artifactregistry.writer` and `roles/container.developer`, bound to your repo. Follow the `google-github-actions/auth` README exactly — this is the fiddliest 30 minutes of the week.
5. Sanity check *outside* Actions first: build locally, `docker push` to Artifact Registry manually, `gcloud container clusters get-credentials`, `kubectl get nodes`. Never debug auth through a CI loop when you can debug it in your own shell.

**Afternoon:**
- `feature/k8s-manifests`: deployment/service/hpa per `01_ARCHITECTURE.md` §7. Apply manually once (`kubectl apply -f k8s/`), confirm 2 healthy pods, port-forward, curl `/analyze` against the cluster. Celebrate briefly.
- `feature/cd-pipeline`: `cd.yml` per §8. Merge → watch Actions → `kubectl get pods -w` shows the rollout. If WIF fights back past ~1 hour of debugging, take the JSON-key fallback and log the TODO — a working pipeline with a documented compromise beats a broken pipeline with perfect intentions.

**Acceptance:** merge to `main` results in new pods running the new SHA with no manual steps.

## Day 5 — Observe, document, rehearse

- Run experiments 1–3 from `01_ARCHITECTURE.md` §9 (self-heal, OOMKill, HPA load test); log each in `docs/observations.md` as hypothesis → action → observation → explanation. Screenshot/paste `kubectl` output.
- Finish README (badges, curl examples, architecture blurb).
- Sweep `docs/next-steps.md` (Electricity Maps swap, live metrics ingestion, Helm, ArgoCD, Standard-mode node experiments).
- Rehearse the demo (below) once, out loud, timed.
- **Cost hygiene:** delete any LoadBalancer; consider scaling to zero or deleting the cluster if the mentor demo is later — recreating from manifests takes minutes and *is itself a flex*.

### Mentor demo script (~10 min)
1. **What it does** (2 min): problem framing — FinOps rightsizing + carbon; one live `/analyze` call via `/docs`.
2. **How it's built** (2 min): repo tree, branch/PR history graph, the decision-log table.
3. **The pipeline** (2 min): show a real Actions run — PR checks, then the main-branch deploy with `rollout status`.
4. **Kubernetes behavior** (3 min): the observations log — kill a pod live if the demo gods allow.
5. **Honest limits + next steps** (1 min): assumptions in the carbon math, `next-steps.md`.

## Risk Register

| Risk | Likelihood | Mitigation |
|---|---|---|
| WIF setup burns day 4 | Medium | Manual-push sanity check first; 1-hour timebox; JSON-key fallback documented |
| GCP quota/billing surprises | Low-Med | Autopilot + ClusterIP keeps cost ≈ free-tier; verify current GKE free-tier terms day 1; billing alert at a small threshold |
| Azure dataset size temptation | Medium | Hard rule: one trace file, sampled, < 5 MB committed |
| HPA won't trigger | Medium | `/analyze` burns real CPU; if 60% never hits, lower CPU request or raise `hey` concurrency — and note *that reasoning* in observations, it's a great finding |
| Scope creep (real-time carbon API, auth, DB…) | High | Everything non-§3 goes to `next-steps.md`; the DoD checklist is the only judge |
| Autopilot pod pending on first scale-up | Low | Expected (node provisioning); wait 1–2 min, document it as an observation — Autopilot trade-off in action |
