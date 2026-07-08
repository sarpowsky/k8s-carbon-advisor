# Datasets & References

> Primary data sources (decided), vetted alternatives (in case a primary disappoints), methodology sources for the carbon math, and prior art to cite at the mentor check-in. Verify links/current versions before relying on details — datasets get reorganized.

---

## 1. Primary: Workload Traces

### Azure Public Dataset — `github.com/Azure/AzurePublicDataset` ✅ chosen
- What: production VM traces from Azure. The V2 trace (2019) covers ~2.6M VMs with **CPU utilization readings at 5-minute intervals** (min/avg/max per reading) plus a `vmtable` with per-VM core count and memory — exactly the join you need for provisioned-vs-used analysis.
- How to use here: download **one** CPU-readings file (they're split into many parts; each part is already large), sample 50–100 VM IDs keeping ≥ 24h of contiguous readings per VM, join core/memory from `vmtable`, commit the < 5 MB result. The sampler script (`scripts/sample_azure_trace.py`) is the reproducibility story — the raw file never enters the repo.
- Honest framing for the mentor: these are *VM* traces used as a stand-in for container usage. The math is identical (provisioned capacity vs. time-series utilization); the label differs. Week-2+ evolution: replace with real pod metrics from your own cluster.
- Note: the repo also contains newer specialized traces (VM packing, serverless/functions traces). The functions traces are a nice future angle (per-invocation rightsizing) — parking lot.

## 2. Primary: Carbon Intensity

### Ember — Yearly Electricity Data ✅ chosen
- What: annual gCO2/kWh grid carbon intensity per country, free CSV, no API key. Ember publishes it directly (ember-energy.org data catalogue).
- Also mirrored/derived at **Our World in Data** (`ourworldindata.org/grapher/carbon-intensity-electricity`) with a clean `Entity,Code,Year,co2_per_kwh` CSV — often the easiest download. Either source is fine; record which one + the year in `constants.py`.
- Trim to the latest year per country; keep ISO codes as your `region` keys.

### Electricity Maps API — planned upgrade, not MVP
- Real-time regional carbon intensity, free tier exists (terms change — check current limits before committing). The swap is architecturally trivial because `carbon_calculator` takes intensity as a plain parameter: replace the CSV lookup in `data_loader` with a cached API call, done. Say exactly that sentence in the check-in — "designed the seam for it" is a senior move.

## 3. Alternative / Backup Datasets (know they exist; use only if needed)

| Dataset | What it is | When you'd switch |
|---|---|---|
| **Google Cluster Traces (2019, Borg)** — `github.com/google/cluster-data` | Container-level (!) resource requests + usage from Borg cells | If the mentor pushes on "but these are VMs, not containers." Heavier to process (BigQuery-scale), so cite it rather than adopt it in week 1 |
| **Alibaba Cluster Trace 2018** — `github.com/alibaba/clusterdata` | 8 days, ~4k machines, co-located containers + batch jobs, includes requested vs used | Strong container-native alternative; more wrangling than Azure's clean CSVs |
| **Bitbrains GWA-T-12** (Grid Workloads Archive, TU Delft) | 1,750 VMs from a managed hosting DC, per-VM CPU/mem time series in simple files | If Azure download logistics annoy you — much smaller and instantly usable |
| **Materna / other GWA traces** | Similar smaller VM trace sets | Same fallback role |
| **CodeCarbon sample data / your own `stress-ng` runs** | Generate synthetic usage on your own machine | Last-resort demo data; also handy for `inline` mode test payloads |

## 4. Methodology Sources (cite these in `constants.py` and the README)

- **Cloud Carbon Footprint (CCF)** — `cloudcarbonfootprint.org` (open-source, Thoughtworks). Its methodology page publishes per-vCPU **min/max wattage coefficients** per cloud provider and the linear interpolation-by-utilization model. This is the canonical open reference for "watts per core" — adopt its numbers, cite it by name. Its docs also explain PUE application order.
- **Google datacenter PUE** — Google publishes fleet-wide PUE (~1.1, updated quarterly at google.com/about/datacenters/efficiency). Use it, make it configurable.
- **Green Software Foundation — SCI (Software Carbon Intensity) spec** — the ISO-standardized formula `SCI = ((E × I) + M) / R`. Your MVP computes the `E × I` term and deliberately omits `M` (embodied carbon) — framing your API's honesty note in SCI terms is check-in gold.
- **Ember methodology notes** — how yearly intensity is derived (generation mix), i.e., why it's an average and what real-time data adds.
- **Kepler** (`sustainable-computing.io`, CNCF sandbox) — measures per-pod energy via eBPF/RAPL. The "measured vs. modeled" contrast positions your tool precisely: you model from traces; Kepler measures live. Future integration candidate.

## 5. Prior Art (the tools your app is a study of)

- **VPA (Vertical Pod Autoscaler)** & **Goldilocks** (Fairwinds) — recommend K8s resource requests from observed usage; your p95-with-headroom rule mirrors their logic.
- **Kubecost / OpenCost** (CNCF) — FinOps cost allocation for K8s; OpenCost also has a carbon-cost angle. Your app is a micro-OpenCost with a carbon numerator.
- **kube-green** — CRD that shuts down workloads off-hours to cut waste/CO2; the "action" counterpart to your "advice."
- **StormForge / PerfectScale** — commercial rightsizing; useful vocabulary source ("slack," "rightsizing," "bin-packing efficiency").

Knowing these turns "student project" into "informed contribution to a known problem space" — one sentence each in the demo is enough.

## 6. Assumptions Ledger (keep in the README, mirrors §4 of the architecture doc)

| Assumption | Value / model | Source | Honest limitation |
|---|---|---|---|
| Watts per vCPU | CCF min/max, linear w/ utilization | Cloud Carbon Footprint | Ignores CPU model differences |
| PUE | ~1.1, configurable | Google published fleet PUE | Fleet avg, not per-region |
| Grid intensity | Yearly avg gCO2/kWh per country | Ember / OWID | Not real-time; big intraday variance in solar/wind-heavy grids |
| Hours per month | 730 | convention | — |
| Scope | Operational energy only | SCI framing | Embodied carbon (M) excluded |
| Workload proxy | Azure VM traces | AzurePublicDataset | VMs ≠ containers; same math, different granularity |
