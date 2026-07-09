# app/core/constants.py
"""Carbon-math coefficients and rightsizing thresholds — one documented home.

Every non-obvious number here carries its source. The wattage/PUE defaults are the
methodology inputs; `config.Settings` re-exposes them as env-overridable knobs so a
Deployment can retune PUE without a rebuild. The verdict/headroom thresholds are the
rightsizing policy and stay here (methodology, not per-deploy config).
"""

from __future__ import annotations

# --- Power model (Cloud Carbon Footprint, average x86 vCPU coefficients) ----------
# CCF publishes a linear power model: a vCPU draws MIN watts at idle and MAX at 100%
# utilization, interpolated linearly in between. These are CCF's cross-provider x86
# averages. https://www.cloudcarbonfootprint.org/docs/methodology/#compute
WATTS_PER_CORE_MIN = 0.74  # W/vCPU at idle
WATTS_PER_CORE_MAX = 3.50  # W/vCPU at 100% utilization

# Power Usage Effectiveness: total facility power / IT power. Google publishes a
# fleet-wide trailing PUE of ~1.10. Configurable because it's the most deploy-specific
# input. https://www.google.com/about/datacenters/efficiency/
DEFAULT_PUE = 1.10

# Convention: a "month" is 730 hours (365 × 24 / 12) for monthly-rate projections.
HOURS_PER_MONTH = 730

# --- Rightsizing policy -----------------------------------------------------------
# Verdict thresholds on p95 CPU utilization (see 02_DEVELOPMENT_PLAN.md §Day 2):
# well under peak headroom ⇒ over-provisioned; brushing the ceiling ⇒ under-provisioned.
OVER_PROVISIONED_P95_PCT = 40.0
UNDER_PROVISIONED_P95_PCT = 90.0

# Recommend the smallest core count that keeps p95 utilization at/under this target,
# i.e. ~30% burst headroom above the 95th-percentile load. Mirrors how VPA/Goldilocks
# size to a percentile plus slack rather than to the average.
RECOMMEND_TARGET_UTIL = 0.70

# Model label echoed in the /analyze response so the assumption is never hidden.
UTILIZATION_MODEL = "linear"
