# Design Note — The Live Path in the Deployed Pod

**Status:** signed off and **implemented** on `feature/live-path-in-pod` · **Week 3, item (a)** ·
gets the Electricity Maps token into the running pod, so `/analyze` serves live readings and
`/forecast` stops returning 503 in-cluster. Manifest + docs changes; the only application change
is the approved `NEGATIVE_TTL_S` bump from §5. Cluster-recreate verification (§7) logged in
[`docs/observations.md`](../observations.md) on 2026-12-20: Secret wiring and `optional: true`
negative check passed; the stored token returned upstream 401 and needs rotation to activate the
live response.

## 1. Goal, and the one thing that must not regress

Two features are verified **locally only**. In the cluster today the pod has no token, so:

| Endpoint | In-cluster today | After this change |
|---|---|---|
| `POST /analyze` | 200, `source: "yearly_average"` | 200, `source: "live"` (TR) |
| `GET /forecast/{region}` | **503** `live_forecast_disabled`, always | 200 with a real plan (TR) |

`/forecast` is the headline of PR #11 and it is currently invisible in the only environment a
demo touches. That is the whole motivation.

**Non-negotiable:** a missing or wrong Secret must never stop a pod from starting. The app's
central promise is that `/analyze` degrades to the CSV average rather than failing; the
manifest must not be the thing that breaks that promise. §4 is where this gets decided, and it
is the one genuine design question in this note.

## 2. Deviation from the brief — we probably do *not* want a GitHub Actions secret

The brief framed this as "GH Actions secret + K8s Secret + `deployment.yaml` env block."
Having read [`cd.yml`](../../.github/workflows/cd.yml), I think the first of those three is a
mistake, and I want your call before building.

`cd.yml` says so itself, in its header:

> Auth is Workload Identity Federation (OIDC) … There are **NO stored secrets**: every value
> below is a non-sensitive repository *variable* (`vars.*`), which is the whole payoff of WIF.

Adding `secrets.ELECTRICITY_MAPS_TOKEN` would put the first long-lived credential into the
repo and cost that property — for no benefit, because **CD never applies `deployment.yaml`**.
It only runs `kubectl set image`, which does not touch `env`. So CD does not need the token at
any point.

| | (A) CD creates the K8s Secret | (B) One-time manual `kubectl create secret` — **recommended** |
|---|---|---|
| GH Actions secret | required | **none** |
| "No stored secrets" property | lost | **kept** |
| Token rotation | push to main | one `kubectl` command |
| Fits existing bootstrap | no | yes — [`gcp-setup.md`](../gcp-setup.md) is already a one-time manual sequence |
| Token lives in | GitHub **and** GKE | **GKE only** |

**Proposal: (B).** The token is created out-of-band, once, on cluster-recreate day, next to the
other bootstrap steps. It keeps the token in exactly one place, and it keeps CD credential-free
— which is a better check-in story than the feature itself ("the deploy pipeline holds no
secrets at all" is the kind of claim a mentor pushes on).

The cost of (B) is honest and worth stating: the Secret is **not** in git, so a cluster
recreate needs the step in §6 or `/forecast` silently goes back to 503. That is a runbook
entry, not a code problem, and §6 adds it.

## 3. The manifest change

`k8s/deployment.yaml` has **no `env:` block at all** today — this adds the first one, to the
`app` container (the one CD patches by name):

```yaml
          env:
            # The live Electricity Maps path. Created out-of-band (docs/gcp-setup.md §6a),
            # NOT by CD — the pipeline stays credential-free WIF, see cd.yml's header.
            - name: ADVISOR_ELECTRICITY_MAPS_TOKEN
              valueFrom:
                secretKeyRef:
                  name: electricity-maps
                  key: token
                  optional: true # ← §4. Absent Secret ⇒ CSV averages, not a dead pod.
            # Free tier entitles exactly ONE zone; the allowlist short-circuits every other
            # region before spending a round trip on a guaranteed 403.
            - name: ADVISOR_ELECTRICITY_MAPS_ZONES
              value: "TR"
```

No new config keys: `env_prefix="ADVISOR_"` means these two map onto the existing
`electricity_maps_token` and `electricity_maps_zones` settings that Week 2 already shipped and
tested. **Zero application code changes** — this PR is manifest + workflow-adjacent docs only.

## 4. The startup-ordering hazard — `optional: true`, deliberately

A `secretKeyRef` **without** `optional: true` is a hard dependency: if the Secret is missing,
the kubelet refuses to start the container and the pod sits in `CreateContainerConfigError`.

That is the *exact* failure class as the Day-4 `USER app` bug in
[`next-steps.md`](../next-steps.md) — a manifest-level config error that kills pods before the
app gets a vote — and it would land on the worst possible day, because the first apply after a
cluster recreate is the moment the Secret is least likely to exist yet.

`optional: true` makes the missing-Secret case behave exactly like every other
no-token environment (CI, a fresh laptop): the variable is simply unset, `from_settings` builds
no HTTP client, `/analyze` serves CSV averages and `/forecast` 503s with
`live_forecast_disabled`. **The manifest degrades the same way the application does**, which is
the property worth protecting.

The tradeoff, stated plainly: a typo'd Secret name fails *silently* — you get a working pod
serving averages instead of a loud crash. The mitigation is §7's verification step, which
checks the `source` field rather than merely checking that pods are Running. I think a
silent-but-correct fallback beats a loud outage for an app whose entire thesis is graceful
degradation, but flag it if you'd rather fail fast.

## 5. Quota arithmetic — and a real problem the note surfaces

Per-pod in-process cache, so N replicas make N× the upstream calls. HPA is
`minReplicas: 2, maxReplicas: 5`, both TTLs default to 1800 s:

| State | Per pod | × 5 replicas | vs. 50 req/h tier |
|---|---|---|---|
| Healthy (TTL 1800 s) | 2/h `latest` + 2/h `forecast` | **20/h** | fine, 2.5× headroom |
| **Sustained failure** (`NEGATIVE_TTL_S` = 300 s) | 12/h × 2 endpoints | **120/h** | **over the tier** |

`NEGATIVE_TTL_S = 300.0` was tuned when the live path only ever ran in one local process. With
5 replicas and now *two* cached endpoints it becomes the dominant consumer, and it is
self-reinforcing: exhausting the quota produces 429s, which are themselves negative-cached at
12/h/slot, which keeps the quota exhausted.

This has never mattered because the token has never been in a pod. Item (a) is precisely what
makes it reachable, so it belongs in this note rather than in the parking lot.

**Proposal:** raise `NEGATIVE_TTL_S` to **900 s** (→ 40/h worst case, under the tier) *or* make
it config like the TTLs. I lean to plain 900 s — one constant, no new env var, and a 15-minute
retry is perfectly reasonable for a source that publishes hourly. This is a one-line change to
`carbon_intensity.py`; it is the only application code I'd touch, and only with your OK, since
it widens the PR beyond "manifest only."

## 6. Runbook additions ([`gcp-setup.md`](../gcp-setup.md))

New **§6a**, immediately *before* the existing §6 render-and-apply one-liner, so ordering is
correct by construction even though `optional: true` means it no longer has to be:

```bash
# Read from .env — never paste the token into a shell that lands in history.
set -a && . ./.env && set +a
kubectl create secret generic electricity-maps \
  --from-literal=token="$ADVISOR_ELECTRICITY_MAPS_TOKEN" \
  --dry-run=client -o yaml | kubectl apply -f -   # idempotent: safe to re-run
```

The `--dry-run | apply` form is deliberate: `kubectl create secret` alone fails on re-run,
which is hostile in a runbook that exists to be replayed after every cluster recreate.

Also added: a line in the recreate checklist stating that **the Secret does not survive cluster
deletion** and must be recreated, or `/forecast` returns to 503.

## 7. Verification (no new automated tests — there is no new code to test)

The existing 125 tests are unaffected: `conftest.py` blanks the token, and this PR ships no
application logic. Verification is operational, and must check *behavior*, not just liveness —
per §4, a mis-named Secret produces healthy pods serving averages.

1. `kubectl get pods -l app=carbon-advisor` → **2/2 Running** (proves §4: no
   `CreateContainerConfigError`).
2. Port-forward, then `POST /analyze` with `region: "TR"` → expect `"source": "live"`, **not**
   `"yearly_average"`. This is the assertion that actually proves the Secret landed.
3. `GET /forecast/TR?duration_hours=3` → expect **200**, not 503, with `source: "live"`.
4. `POST /analyze` with `region: "DE"` → still `"yearly_average"` (proves the zone allowlist
   short-circuits rather than burning a request on a guaranteed 403).
5. **Negative check:** `kubectl delete secret electricity-maps`, restart the deployment, and
   confirm pods still reach 2/2 Running with `/analyze` back on averages. This is the §4
   guarantee, and it is worth demonstrating live at the check-in.

Budget: steps 2–3 spend **≤ 2** Electricity Maps requests (one per endpoint, then cached for
30 min); step 4 spends **0**.

## 8. Out of scope → [`next-steps.md`](../next-steps.md)

- **Observability of live-vs-fallback** — item (c). It only becomes meaningful once this lands,
  and it is the natural successor.
- **Secret Manager / External Secrets Operator** — the "right" answer at scale; a one-time
  `kubectl create secret` is proportionate to a one-zone free-tier token on a demo cluster.
- **Rotation policy, sealed-secrets, GitOps** — same reasoning.
- **Shared cross-pod cache (Redis)** — would collapse the §5 arithmetic to 1×, but puts state
  back into a deliberately stateless app. Already parked; §5's constant change is the cheap fix.
- **Multi-zone** — still blocked by the free tier, not by this.

## 9. Build order (on sign-off)

1. Branch `feature/live-path-in-pod`.
2. `k8s/deployment.yaml` — the `env` block (§3). Manifest-only commit.
3. `NEGATIVE_TTL_S` 300 → 900 (§5), **only if you approve widening scope**; separate commit so
   it can be dropped cleanly.
4. `docs/gcp-setup.md` §6a + the recreate-checklist line (§6).
5. `docs/next-steps.md` — tick the "Live path in the deployed pod" entry, add §8's parked items.
6. PR, self-review, CI green. **CI cannot exercise any of this** (no cluster, no token) — green
   here means "nothing was broken," and the real proof is §7 on recreate day.

**Not merged on check-in day.** This touches a proven-green manifest; it lands on
cluster-recreate/prep day, with §7 run immediately after the first apply.

## Sources

- [`cd.yml`](../../.github/workflows/cd.yml) — the "no stored secrets" WIF property (§2).
- [`k8s/deployment.yaml`](../../k8s/deployment.yaml), [`k8s/hpa.yaml`](../../k8s/hpa.yaml) — no
  existing `env:` block; `maxReplicas: 5` (§3, §5).
- [`carbon_intensity.py`](../../app/services/carbon_intensity.py) — `NEGATIVE_TTL_S`, the zone
  allowlist short-circuit, `from_settings` token handling (§5).
- Kubernetes docs — `secretKeyRef.optional` semantics and `CreateContainerConfigError` (§4).
- [`next-steps.md`](../next-steps.md) — the Day-4 `USER app` precedent for manifest-level
  config errors killing pods (§4).
