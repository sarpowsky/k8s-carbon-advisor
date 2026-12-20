# Kubernetes Observation Log

> This file **is** the mentor demo. Each experiment is logged as
> **hypothesis → action → observation → explanation**, with real, pasted `kubectl`
> output. The point of the week was never the Python app — it was *watching* Kubernetes
> behave, and being able to explain what happened and why.

**Cluster:** GKE **Autopilot** `carbon-advisor`, region `europe-west3`, k8s `v1.35`.
**Workload:** Deployment `carbon-advisor`, 2 replicas, image pinned to the main-branch git
SHA `89ebcbf` (CD-deployed). Service `ClusterIP :80 → containerPort 8000`. HPA min 2 / max 5,
target 60 % CPU of the **request** (250m). All runs on 2026-07-19.

Baseline the experiments start from:

```
$ kubectl get deploy,svc,hpa -l app=carbon-advisor
NAME                             READY   UP-TO-DATE   AVAILABLE   AGE
deployment.apps/carbon-advisor   2/2     2            2           2d3h

NAME                     TYPE        CLUSTER-IP      PORT(S)
service/carbon-advisor   ClusterIP   34.118.228.73   80/TCP

NAME                                                 REFERENCE                   TARGETS       MINPODS   MAXPODS   REPLICAS
horizontalpodautoscaler/carbon-advisor               Deployment/carbon-advisor   cpu: 1%/60%   2         5         2
```

---

## Experiment 1 — Pod-kill self-healing

**Hypothesis.** Deleting one pod won't cause an outage: the Deployment's ReplicaSet keeps
`replicas: 2` as its declared truth, so it will immediately create a replacement, and the
Service will keep serving from the surviving pod the whole time (zero downtime).

**Action.** Delete one pod, watch the replacement come up, and — separately — hammer the
Service with a health probe throughout to measure any dropped requests.

```
$ kubectl delete pod carbon-advisor-7cfb7b9995-8tb7r --wait=false
pod "carbon-advisor-7cfb7b9995-8tb7r" deleted
```

**Observation.** The ReplicaSet created a replacement **within the same second**, and it was
`Ready` **~10 s** after the delete (image was already cached on the node, so no pull):

```
$ kubectl get pods -l app=carbon-advisor -w
NAME                              READY   STATUS              AGE
carbon-advisor-7cfb7b9995-8tb7r   1/1     Running             3h33m
carbon-advisor-7cfb7b9995-8tb7r   1/1     Terminating         3h33m
carbon-advisor-7cfb7b9995-glhgh   0/1     Pending             0s     # RS reacts instantly
carbon-advisor-7cfb7b9995-glhgh   0/1     ContainerCreating   1s
carbon-advisor-7cfb7b9995-glhgh   0/1     Running             4s
carbon-advisor-7cfb7b9995-glhgh   1/1     Running             10s    # readiness probe passes
```

```
$ kubectl get events --sort-by=.lastTimestamp | grep -E 'SuccessfulCreate|Killing|Pulled'
Normal  SuccessfulCreate   replicaset/carbon-advisor-7cfb7b9995   Created pod: ...-glhgh
Normal  Killing            pod/...-8tb7r                          Stopping container app
Normal  Pulled             pod/...-glhgh   Container image "...:89ebcbf..." already present on machine
```

**Zero-downtime check — and a methodology trap I walked into first.** My first probe ran
`curl` through `kubectl port-forward` and reported **213 / 220 requests failed**. That looked
like a catastrophic outage — but it's an artifact of the tool, not the cluster:
`port-forward` opens a tunnel to **one specific pod**, bypassing the Service's kube-proxy
load-balancing. It had pinned to the pod I killed, so the tunnel died and never recovered.
That is *not* how a real client reaches the Service.

Re-run from **inside** the cluster, hitting the Service DNS name (real load-balancing across
Ready endpoints), the truth comes out — **250 / 250 requests returned 200, zero failures**,
across the whole kill-and-replace window:

```
$ kubectl run svc-probe --image=curlimages/curl -- \
    sh -c 'i=0; while [ $i -lt 250 ]; do curl -s -o /dev/null -w "%{http_code}\n" \
           http://carbon-advisor.default.svc.cluster.local/health; i=$((i+1)); sleep 0.2; done'
# ... delete an app pod mid-run ...
$ kubectl logs svc-probe | awk '{print}' | sort | uniq -c
    250 200      # every request succeeded
```

**Explanation.** Two controllers cooperate. The **ReplicaSet** enforces the declared replica
count — a deleted pod is a diff from desired state, reconciled immediately (`SuccessfulCreate`).
The **Service + readiness probe** enforce availability: a pod only receives traffic once
`/health` passes, and a terminating pod is pulled from the endpoints list *before* it stops
serving, so in-flight routing never lands on a dead pod. The surviving replica absorbs 100 %
of traffic during the ~10 s gap. **Takeaway:** "works via port-forward" and "works through the
Service" are different claims — always measure availability the way real clients connect.

*Bonus (Autopilot bin-packing):* the events also showed a **transient** `FailedScheduling`
("Insufficient memory") that resolved ~1 s later — the replacement briefly didn't fit on the
existing nodes, then scheduled onto the same node as the terminating victim released its
resource reservation.

---

## Experiment 2 — Hitting the memory limit (OOMKill → CrashLoopBackOff)

**Hypothesis.** A container that exceeds its memory **limit** is killed by the kernel
(`OOMKilled`, exit 137), and because a Deployment always restarts a failed container, repeated
kills escalate into `CrashLoopBackOff` with exponential back-off.

**Action — and an Autopilot finding.** The plan was "drop the memory limit to 32Mi and watch
it die." On **Autopilot that doesn't work**: it enforces a minimum memory-to-CPU ratio
(≈ 1 GiB per vCPU), so a 32Mi request/limit on a 250m-CPU pod is silently **normalized up to
256Mi**:

```
$ kubectl apply -f oom-test.yaml     # requested memory: 32Mi
$ kubectl get pod -l app=carbon-advisor-oom \
    -o jsonpath='{.items[0].spec.containers[0].resources}'
requests={"cpu":"250m","memory":"256Mi","ephemeral-storage":"1Gi"}
limits={"cpu":"500m","memory":"256Mi","ephemeral-storage":"1Gi"}   # 32Mi → 256Mi
```

The app's real footprint is only ~70Mi, so it fits 256Mi comfortably — no OOM. (On a
**Standard** cluster the 32Mi limit *would* stick and the pandas load alone would trip it.
Noted as an Autopilot-vs-Standard difference.) So to demonstrate the mechanism *within*
Autopilot's allowed envelope, I kept the honest 256Mi limit and had a **separate** temp
deployment (label `app: carbon-advisor-oom`, so its crashing pods never join the real
Service's endpoints) deliberately allocate 400 MiB:

```yaml
command: ["python", "-c"]
args: ["import time; b = bytearray(400*1024*1024); time.sleep(3600)"]   # 400MiB > 256Mi limit
```

**Observation.** The container is OOMKilled ~2 s into every start, restart count climbs, and
the kubelet backs off between restarts (`CrashLoopBackOff`):

```
$ kubectl get pods -l app=carbon-advisor-oom
NAME                                  READY   STATUS      RESTARTS       AGE
carbon-advisor-oom-...-648v7          0/1     OOMKilled   3 (31s ago)    57s

$ kubectl describe pod carbon-advisor-oom-...-648v7
    State:          Terminated
      Reason:       OOMKilled
      Exit Code:    137
    Last State:     Terminated
      Reason:       OOMKilled
      Exit Code:    137
    Restart Count:  3
  Warning  BackOff  kubelet  Back-off restarting failed container app   # ← CrashLoopBackOff
```

**Explanation.** A memory **limit** is a hard cgroup ceiling. When RSS crosses it, the kernel
OOM killer reaps the process — exit code **137 = 128 + 9 (SIGKILL)**, surfaced by Kubernetes
as `reason: OOMKilled`. The Deployment's `restartPolicy: Always` restarts it; because it dies
again immediately, the kubelet inserts a growing back-off delay (10s, 20s, 40s…) and reports
`CrashLoopBackOff`. This is exactly why the manifest's memory **limit** must sit above real
peak usage: a CPU limit only *throttles*, but a memory limit *kills*. **Takeaway:** the naive
"lower the limit" recipe is cluster-mode-specific — Autopilot floors your resources, so you
provoke OOM by exceeding a legitimate limit, not by setting an illegal one.

---

## Experiment 3 — HPA scale-up (and scale-down) under load

**Hypothesis.** Sustained CPU load on `/analyze` (which does genuine pandas work per request)
will push average CPU past the 60 %-of-request target; the HPA will add replicas up to
`maxReplicas: 5`; and after load stops it will scale back to `minReplicas: 2`, but only after
a delay (the downscale stabilization window that prevents flapping).

**Action.** Flood the Service from an in-cluster load pod (64 threads, ~5 min) while sampling
the HPA, replica count, and per-pod CPU every 15 s.

**Observation — scale-up.** From a cold 2 pods at `1%`, the HPA reached `maxReplicas` in
**under a minute**:

```
time       hpa_target   ready/total  desired   per-pod cpu
19:16:26   1%/60%       2/2          2          2m 2m                    ← load begins
19:16:44   111%/60%     2/4          4          250m 294m 249m           ← rescale → 4
19:17:01   164%/60%     4/5          5          250m 294m 249m           ← rescale → 5 (max)
19:17:37   126%/60%     5/5          5          208m 400m 270m 360m
19:19:05   114%/60%     5/5          5          329m 171m 275m 296m 295m ← pinned at max
19:21:42   20%/60%      5/5          5          100m 52m 78m 42m 29m     ← load stops
19:22:17   4%/60%       5/5          5          2m 3m 2m 2m 2m
```

```
$ kubectl describe hpa carbon-advisor        # Events
Normal  SuccessfulRescale   New size: 4; reason: cpu resource utilization (percentage of request) above target
Normal  SuccessfulRescale   New size: 5; reason: cpu resource utilization (percentage of request) above target
Normal  HpaProfilePerformance   The HPA rescaled target based on performance profile
$ kubectl logs loadgen --tail=1
done: 44847 requests in 300s (~149/s)
```

**Observation — scale-down.** After load stopped (CPU back to ~4 %), replicas held at 5 for
the stabilization window, then stepped back to 2:

```
time       target    ready/total
19:21:42   20%/60%   5/5       ← load just stopped, CPU falling
19:23:13   1%/60%    5/5       ← held at max through the stabilization window...
19:26:28   1%/60%    5/5       ← ...still 5, ~5 min after CPU dropped
19:26:49   1%/60%    2/2       ← stepped straight back to minReplicas
```

```
$ kubectl describe hpa carbon-advisor        # scale-down event
Normal  SuccessfulRescale   New size: 2; reason: cpu resource utilization (percentage of request) below target
```

CPU fell below target at ~19:21:42 and the HPA scaled down at ~19:26:49 — a **~5-minute lag**,
exactly the default 300 s downscale stabilization window. It went **5 → 2 in one step** (not
gradually): with CPU at ~1 %, `ceil(5 × 1/60) = 1`, clamped to `minReplicas = 2`.

**Explanation.** The HPA's control loop computes
`desiredReplicas = ceil(currentReplicas × currentUtil / targetUtil)`. At `164%` with 2 pods,
`ceil(2 × 164/60) = 6`, clamped to `maxReplicas = 5`. Note the CPU **stayed above 60 % even at
5 pods** — the offered load exceeded what 5 replicas can serve at target, so the HPA "wanted"
more but was capped; that's the max ceiling doing its job, not a failure. Two Autopilot notes:
each scale-up event needed a *new node* provisioned behind the scenes (Autopilot's cost for not
managing nodes yourself), and the `HpaProfilePerformance` event is GKE's optimized HPA profile,
which reacts faster than the upstream default. **Scale-down is deliberately asymmetric**: the
default 5-minute downscale stabilization window holds capacity in case load returns, trading a
few minutes of over-provisioning for protection against replica *flapping* — which would churn
pods, thrash connections, and (on Autopilot) bounce nodes. **Takeaway:** the HPA measures
against the *request* (250m), not the limit (500m); "60 %" is 150m per pod, and everything the
autoscaler did followed from that one number.

---

## Incident log — infra behaviors worth explaining at the check-in

These weren't scripted experiments; they're things the cluster taught us during Day-4 bootstrap
and Day-5 runs. Each is a one-liner the mentor might probe.

### A. `runAsNonRoot` + a non-numeric `USER` = pods that never start
The first apply put both pods in `CreateContainerConfigError`:
*"container has runAsNonRoot and image has non-numeric user (app), cannot verify user is
non-root."* The kubelet checks `runAsNonRoot` **before** starting the container, so it can't
read `/etc/passwd` to resolve a username — an unverifiable name is treated as a failure, not a
maybe. Fixed by pinning `USER 10001` (numeric) in the Dockerfile. The kicker: the image ran
fine under `docker run` all of Day 3 — the constraint is **Kubernetes'**, not Docker's, which
is precisely why "works locally" isn't the bar.

### B. Autopilot preserved the request/limit gap (bursting is available)
Autopilot did **not** normalize requests up to limits on this cluster version — the live pod
keeps `requests cpu 250m / mem 256Mi` under `limits cpu 500m / mem 512Mi`, so burst headroom
exists and the HPA baseline is the 250m request as designed. Autopilot *did* inject
`ephemeral-storage: 1Gi` of its own accord.

```
$ kubectl get deploy carbon-advisor -o jsonpath='{.spec.template.spec.containers[0].resources}'
{"requests":{"cpu":"250m","memory":"256Mi","ephemeral-storage":"1Gi"},
 "limits":{"cpu":"500m","memory":"512Mi","ephemeral-storage":"1Gi"}}
```

Contrast with Incident/Experiment 2: Autopilot leaves a *sane* request/limit gap alone, but
**floors** an absurdly small one (32Mi → 256Mi). Same policy engine, both directions.

### C. Mutable tag + `IfNotPresent` = the node serves a stale image
During the Day-4 manual bootstrap, re-pushing a fixed `:manual` tag and restarting re-ran the
**old cached layer** ("image already present on machine"). Rolling by `@sha256:` digest forced
the real image — the same silent-drift trap the deployment comment warns about, and exactly why
CD pins an immutable `:<git-sha>` instead of `:latest`.

---

## Week 3 — Live path in the deployed pod (cluster recreate + §7 verification)

**2026-12-20.** PR #12 merged the `electricity-maps` Secret wiring while the cluster was still
torn down for cost hygiene, so its CD run pushed the image and then failed at *Get GKE
credentials* (`not found: projects/k8scarbon/locations/europe-west3/clusters/carbon-advisor`).
This is the cluster-recreate pass from `docs/design-notes/live-path-in-pod.md`: recreate, create
the Secret, apply, verify behavior, and reconcile CD.

**Actions.** Recreated the Autopilot cluster (`create-auto`, k8s `1.36.6`, ~minutes), fetched
credentials, created the `electricity-maps` Secret from `.env` per `gcp-setup.md` §6a, and
rendered `deployment.yaml` with the image the merge CD run had already pushed
(`carbon-advisor:cf3e84ab8ab90d33dac48e982b04aa15ed9de0aa`). The first `rollout status` timed out
at 180 s while Autopilot provisioned the node behind the first pods — normal for a cold cluster;
the rollout completed once the node was Ready.

**Positive path (§7 steps 1–4) — and a real finding.** Both pods reached **2/2 Running** with the
Secret mounted (`token_set=yes`, `ADVISOR_ELECTRICITY_MAPS_ZONES=TR`, `secretKeyRef Optional: true`).
The stored `.env` token, however, now returns **401 Unauthorized** from Electricity Maps for both
latest and forecast. The app's fallback guarantee held exactly as designed:

- `POST /analyze` (`TR`) → **200**, `source: "yearly_average"`, `474.7 gCO₂/kWh`
- `GET /forecast/TR?duration_hours=3` → **503**, `reason: "upstream_unavailable"`
- pod logs show the WARNING lines with the 401 URLs, negative-cached once per 900 s window

So the manifest/Secret wiring is proven; the token itself has expired or been revoked since August
and needs rotating in the Electricity Maps portal (re-run §6a + rollout restart; no code change).

**Negative check (§7 step 5).** Deleted the Secret and restarted the Deployment: pods stayed
**2/2 Running** (`token_set=no`), `POST /analyze` returned **200** `yearly_average`, and
`GET /forecast/TR` returned **503** with `reason: "live_forecast_disabled"`. This is the
`optional: true` guarantee demonstrated live — a missing Secret degrades identically to a fresh
laptop/CI instead of parking pods in `CreateContainerConfigError`.

**Reconcile.** Recreated the Secret, rolled out, and re-ran CD run `50660802040`: all steps green
including *Get GKE credentials* and *Roll Deployment*.

---

## Scorecard vs. the Definition of Done

| DoD experiment | Status |
|---|---|
| Pod-deletion self-heal | ✅ replacement Ready ~10s, 250/250 requests served |
| OOMKill from a memory limit | ✅ exit 137 / `OOMKilled` → `CrashLoopBackOff` (restart count 1→2→3) |
| HPA scale-up under load | ✅ 2 → 5 replicas in < 1 min; scaled back to 2 after the window |

---

## Appendix — demo run-sheet (rehearsed & timed, ~10 min)

Dry-ran once end-to-end; every command below executed clean. Times are the *narration* budget
(the commands themselves are near-instant). **Pre-flight:** the cluster is torn down for cost, so
recreate it first — `gcloud container clusters create-auto carbon-advisor --location europe-west3`,
then the [`docs/gcp-setup.md`](gcp-setup.md) §6 bootstrap apply — and start a
`kubectl port-forward svc/carbon-advisor 8080:80` in a spare pane. Then reconcile main's CD
history: the merge that added this log ran CD while the cluster was gone, so run `29695705810` is
red at *Get GKE credentials* (build+push passed, rollout skipped). Once the cluster is back,
`gh run rerun 29695705810` re-runs it against `8ecf863` — get-creds and rollout now succeed — so
the pipeline reads green for the demo.

| # | Section (time) | Commands / what to show |
|---|---|---|
| 1 | **What it does** (2m) | Frame the problem (FinOps rightsizing + carbon). One live call: open `http://localhost:8080/docs`, or `curl -s localhost:8080/analyze -X POST -H 'content-type: application/json' -d '{"workload":{"source":"dataset","vm_id":"sample-0000"},"region":"TR"}'`. Point at the echoed `assumptions` block — "an estimator that hides its assumptions is a toy." |
| 2 | **How it's built** (2m) | `git log --graph --oneline --all`; `gh pr list --state merged` (8 PRs, clean feature branches); the decision-log table in [`01_ARCHITECTURE.md` §10](context/01_ARCHITECTURE.md). |
| 3 | **The pipeline** (2m) | `gh run list --workflow=cd.yml` → recent runs green: the reconciled `8ecf863` run (see pre-flight) and PR #7's green 1m49s run on `89ebcbf`; `gh run view <id>`. Optional live flourish: push a one-line doc commit via a quick PR to `main` and watch CI (on the PR) then CD (`rollout status`) fire — skip it if you'd rather not run CD live. |
| 4 | **Kubernetes behaviour** (3m) | Walk this log. Live self-heal: `kubectl get pods` → `kubectl delete pod <name> --wait=false` → `kubectl get pods -w` (replacement Ready in ~10s). Then talk through the OOMKill and HPA sections here rather than re-running them (they take minutes). |
| 5 | **Honest limits + next steps** (1m) | The "Known simplifications" from the carbon method; the scorecard above; [`next-steps.md`](next-steps.md) (Electricity Maps, live metrics, Helm/ArgoCD). |

**Gotchas the rehearsal surfaced — don't get caught live:**
- **Never demo "zero downtime" through `port-forward`** — it pins to one pod and dies if you kill
  that pod (Experiment 1). Either narrate the logged 250/250 result, or probe from an in-cluster pod.
- **The live pod-kill is the safe crowd-pleaser** (heals in ~10s, ran twice today with zero drops).
  The OOMKill and HPA load runs take minutes — *show the logged output*, don't run them live.
- **Recreate the cluster before you start** (see pre-flight) — CD also won't go green on a merge until
  the cluster exists again.
