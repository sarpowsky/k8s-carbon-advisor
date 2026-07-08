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
