# Next Steps — Scope Parking Lot

Anything that isn't in `docs/context/00_PROJECT_INSTRUCTIONS.md` §3 (Week-1 MVP scope) lands here
instead of in code. Revisit at the mentor check-in as "known next steps."

## Deferred by design (out of scope for Week 1)

- **Real-time carbon data** (Electricity Maps API) — swap the CSV lookup in `data_loader` for a
  cached API call; `carbon_calculator` already takes intensity as a plain parameter, so the seam exists.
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
