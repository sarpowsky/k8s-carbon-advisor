# Next Steps — Scope Parking Lot

Anything that isn't in `docs/context/00_PROJECT_INSTRUCTIONS.md` §3 (Week-1 MVP scope) lands here
instead of in code. Revisit at the mentor check-in as "known next steps."

## Deferred by design (out of scope for Week 1)

- ~~**Real-time carbon data** (Electricity Maps API)~~ — **done in Week 2**, see
  [`design-notes/electricity-maps.md`](design-notes/electricity-maps.md). Follow-ons parked below.
- **Live cluster metrics** (Prometheus / metrics API ingestion) — the Azure trace is a stand-in;
  Week-2+ would replace it with real pod metrics from our own cluster.
- **Container-level traces** (Google Borg 2019 / Alibaba 2018) — answer to "but these are VMs, not
  containers"; heavier to process, so cited rather than adopted this week.
- **Embodied carbon** (the SCI `M` term) — MVP computes only the operational `E × I` term and says so
  in the API response metadata.
- **Databases, persistence, auth, rate limiting** — none needed; the app is stateless and read-only.
- **Helm / Kustomize / Terraform / GitOps (ArgoCD)** — mention as known next steps; don't build.
- **GKE Standard mode** with a small node pool — only if we specifically want node-level behavior;
  Autopilot is the Week-1 choice.
- **Kepler (CNCF)** — measured per-pod energy via eBPF/RAPL; the "measured vs. modeled" contrast is a
  future integration angle.

## Deferred from Week-2 Electricity Maps integration

Scoped out of the PR deliberately; each is a clean follow-on rather than a gap.

- ~~**Settle v3 vs v4.**~~ **Done 2026-08-12** — it is v4 (`https://api.electricitymaps.com/v4`),
  confirmed with a real token and now the default. The base URL stays config, so the next version
  bump is still a one-env-var change.
- ~~**Live path in the deployed pod.**~~ **Done** — the Deployment reads an out-of-band
  `electricity-maps` Secret via `secretKeyRef.optional: true` plus a `TR` zone allowlist; the
  runbook lives in [`gcp-setup.md`](gcp-setup.md) §6a and the design note in
  [`design-notes/live-path-in-pod.md`](design-notes/live-path-in-pod.md). CD stays credential-free
  WIF. Remember the Secret does not survive cluster deletion — recreate it or `/forecast` returns
  to 503.
- **`/zones`-driven zone mapping.** We pass our ISO-3166-1 alpha-2 code straight through as the zone
  key. Right for most countries, wrong for sub-national grids (`US-CAL-CISO`, `CA-ON`) and for
  countries EM doesn't cover — those just fall back. A real mapping table sourced from `/zones` would
  fix it. Related: the API takes `dataCenterProvider` / `dataCenterRegion` params (e.g. `gcp` +
  `europe-west3`), which is the *natural* lookup for us given we're a GKE workload — arguably better
  than country-level for the demo story.
- **Shared cache across pods.** Cache is per-pod in-process, so N replicas make N× the upstream calls
  (bounded, and fine inside the free tier's 50/h at HPA max 5). Redis/memcached would make it one —
  but it puts state back into a deliberately stateless app, so it needs a real reason first.
- ~~**Forecast endpoints / carbon-aware scheduling.**~~ **Done 2026-08-14** — `GET /forecast/{region}`,
  see [`design-notes/carbon-aware-scheduling.md`](design-notes/carbon-aware-scheduling.md). Worth
  recording that the premise parked here was **wrong**: on the real Turkish grid the 24 h spread is
  only 1.18×, and 03:00 is the *dirtiest* hour of the 25, not the cleanest. Shifting a job buys
  ~0.4–2%. The feature reports that honestly instead of quoting the folk wisdom. Follow-ons below.
- **Observability of the fallback.** No metric distinguishes "served live" from "quietly fell back for
  six hours". A Prometheus counter on cache-hit / fallback / stale rates is the honest fix; today it's
  a WARNING log line per negative-cache window. Now unblocked by the live path landing in-cluster.
- **Historical time-series + `power-breakdown`**, and the other query knobs
  (`emissionFactorType=direct`, `temporalGranularity`, `disableEstimations`).
- **Persisting live readings** for trend analysis — needs storage, which the app deliberately lacks.

## Deferred from the carbon-aware scheduling PR

Scoped out deliberately; each is a clean follow-on rather than a gap.

- **`power-breakdown/forecast` is not entitled** on the free tier (**401**, checked with a real token
  on 2026-08-12). `carbon-intensity/history` *is* (**200**) and is tempting for trend analysis, but
  it needs storage to be worth anything — see the persistence entry above.
- **Acting on the recommendation.** `/forecast` advises; it does not create CronJobs, patch schedules
  or move workloads. Mutating the cluster from inside the app would need RBAC, a write path and a
  much harder safety argument than a read-only advisor does. The natural demo bridge is a client that
  reads `/forecast` and *suggests* a `kubectl` command, not one that runs it.
- **Multi-zone comparison** ("run it in `SE` instead of `TR`") — the obvious follow-on to shifting in
  *time* is shifting in *space*, and on a gas-dominated grid it is where the real savings are. Blocked
  by the free tier entitling exactly one zone, not by the code: `get_forecast()` is already per-zone.
- **The forecast's own "now" disagrees with the latest reading.** Observed live on 2026-08-14: the
  forecast's current hour said 331 gCO₂/kWh while `carbon-intensity/latest` said 280 (~18% apart).
  Both are modelled for TR, and they're different models. Nothing to fix — but if the two ever appear
  side by side in one response, the discrepancy needs explaining rather than averaging away.
- **Localising timestamps.** Everything is UTC and labelled as such; an Istanbul reader has to add 3.
  A `?tz=` parameter would be a nicety, but a wrong timezone is worse than an explicit UTC one.
- **`isEstimated` for forecasts.** Forecast entries don't carry the flag that `latest` does, so the
  route says "modelled, not measured" in prose. If EM ever adds it per-point, surface it per-point.

## Deferred from the live-path-in-pod PR

Scoped out deliberately; the token is in GKE only and CD stays credential-free.

- **Secret Manager / External Secrets Operator** — the "right" answer at scale; a one-time
  `kubectl create secret` is proportionate to a one-zone free-tier token on a demo cluster.
- **Rotation policy, sealed-secrets, GitOps-managed Secrets** — same reasoning. Today rotation is
  re-running the idempotent §6a apply and restarting the Deployment (env from a Secret is fixed
  at container start). Sealing the Secret into git would put the token back in the repo.
- **Shared cross-pod cache (Redis)** and **multi-zone comparison** stay parked above: the former
  would put state back into a deliberately stateless app (the 900 s negative TTL is the cheap fix),
  the latter is blocked by the free tier entitling one zone, not by the code.

## Housekeeping / tech-debt noticed

- **Starlette `TestClient` deprecation warning** — Starlette 1.3 warns that using `httpx` with the
  test client is deprecated in favor of `httpx2`. Harmless for now (a warning, not a failure); revisit
  when the ecosystem settles rather than chasing a churny pin today.
- **CI/CD actions emit a Node-20 deprecation annotation (non-fatal).** `actions/checkout@v4` (both
  workflows) and the three `google-github-actions/*@v2` steps in `cd.yml` (`auth`, `setup-gcloud`,
  `get-gke-credentials`) declare the Node 20 runtime that GitHub is retiring; the runner already
  force-runs them on Node 24 and just prints a warning. **Decision: don't bump yet.** It's cosmetic —
  the actions work — and the current majors are a real jump (`checkout` is now **v7**, the three
  google actions **v3**) whose input/behaviour changes would mean re-validating the WIF auth flow.
  Churning a green, proven CD right before the mentor check-in trades the pipeline's fiddliest, most
  valuable part for warning-cleanup with zero functional gain. Revisit at the next maintenance window
  (or when GitHub hard-fails Node 20): bump `actions/checkout@v4 → v5`+ and `google-github-actions/*@v2
  → v3`, then re-run CD once on a throwaway commit to confirm auth + rollout still pass.

## Discovered during Day 4 (GKE bootstrap — check-in material)

- **`runAsNonRoot: true` + `USER app` = pods that never start.** The first apply put both pods in
  `CreateContainerConfigError`: *"container has runAsNonRoot and image has non-numeric user (app),
  cannot verify user is non-root"*. The kubelet enforces `runAsNonRoot` **before** starting the
  container, so it can't read `/etc/passwd` to resolve a username → an unverifiable name is treated
  as a failure, not a maybe. Fixed by pinning `--uid 10001` in the Dockerfile and using `USER 10001`.
  Same user, but now the image is self-describing. Good demo point: the container ran fine under
  `docker run` all of Day 3 — the constraint is Kubernetes', not Docker's, which is exactly why
  "works locally" isn't the bar.
- **Mutable tag + `IfNotPresent` = the node serves you a stale image.** After rebuilding `:manual`
  with the fix, a plain restart would have re-run the *old* cached layer ("Image ... already present
  on machine"). Rolled by `@sha256:` digest instead. This is the same silent-drift trap the
  `deployment.yaml` comment warns about, met in the wild — and it's *why* CD pins `:<git-sha>`.
- **Autopilot did NOT normalize requests up to limits** — pods kept `cpu: 250m/500m`,
  `memory: 256Mi/512Mi`, so pod bursting is available on this cluster version (1.35). The HPA
  baseline is therefore the 250m request as designed, not the limit. Resolves the open question in
  the `deployment.yaml` resources comment; Autopilot did inject `ephemeral-storage: 1Gi` on its own.

## Discovered during Day 3 (containerization — check-in material)

- **Image landed at ~327 MB, over the ~300 MB target.** The `01_ARCHITECTURE.md` §6
  estimate ("slim + pandas ~250 MB") predates the pinned **pandas 3.0 + numpy**, which
  are ~110 MB of deps on their own. Multi-stage + venv pruning (drop pip/wheel, the
  bundled pandas/numpy test suites, and `.so` debug symbols via `strip`) already cut it
  from ~436 MB (−25%). The remaining levers each cross a Week-1 boundary, so they're
  parked here:
  - **Slimmer base** — Alpine (musl) or a distroless runtime instead of `python:3.12-slim`
    (178 MB). Alpine needs musllinux wheels for numpy/pandas and can surprise; contradicts
    the fixed `python:3.12-slim` stack choice.
  - **Drop `uvicorn[standard]`** → plain `uvicorn` to shed uvloop/httptools/watchfiles.
    `watchfiles` is only for `--reload` (dev), so it's dead weight in the image — but
    changing a pin mid-week is exactly what §4 says not to do. Revisit deliberately.
  - Dropping `.pyc` bytecode saves ~18 MB but only reaches ~309 MB (still over) while
    slowing pod cold-start — not worth it.

## Discovered during Day 1 (dataset logistics — check-in material)

- **Azure blob links are dead → GitHub Release.** The `azurepublicdatasettraces.blob.core.windows.net`
  URLs printed in most tutorials now return HTTP 409 (public access disabled on the storage account).
  The V2 trace is served from the repo's GitHub Release `dataset-v2`; `sample_azure_trace.py` points
  there. Good "datasets get reorganized — verify before relying" anecdote.
- **One V2 file ≠ 24h.** The plan assumed one CPU-readings file holds ≥24h per VM. It doesn't: V2
  splits the 30 days into 195 files of ~3.4h each covering all ~2.6M VMs, so a 24h window needs ~7
  consecutive files (~6 GB) plus the 417 MB `vmtable`. The sampler streams in order and stops once the
  window is covered; the committed result is still 0.64 MB.
- **Bitbrains fallback (TU Delft GWA host) was unreachable** at build time — noted in case Azure
  logistics ever force the switch; a mirror would need sourcing first.
