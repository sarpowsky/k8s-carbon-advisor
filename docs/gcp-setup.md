# GCP Setup — one-time cloud plumbing (Day 4 morning)

Everything here is run **once**, by hand, in your own `bash` shell with `gcloud` + `gh`
already authenticated. It creates the pieces `cd.yml` assumes exist: an Artifact Registry
repo, a GKE Autopilot cluster, and Workload Identity Federation (WIF) so GitHub Actions can
authenticate to GCP **with no downloaded key file**. Region is `europe-west3` (Frankfurt).

> Why WIF instead of a service-account JSON key: a key is a long-lived secret that leaks and
> never expires. WIF exchanges GitHub's short-lived OIDC token for scoped GCP credentials, so
> there is **nothing to store** — every value ends up in a repo *variable*, not a secret.
> ~30 min of setup, and it's the single most "professional" thing in the pipeline.

## 0. Prerequisites — install the toolchain (CachyOS / Arch)

`docker` and `gh` are already here; `gcloud`, `kubectl`, and the GKE auth plugin are not. On
Arch, `kubectl` is in the official repos while `gcloud` + its components come from the AUR
(via `paru`). Gotcha: an **AUR-installed `gcloud` disables `gcloud components install …`** — the
auth plugin is therefore a separate AUR package, not a component subcommand.

```bash
sudo pacman -S kubectl
paru -S google-cloud-cli google-cloud-cli-component-gke-gcloud-auth-plugin

gcloud --version                       # confirm gcloud is on PATH
gcloud auth login                      # opens a browser; pick your Google account
gcloud auth application-default login  # ADC — used by client libraries
gh auth status                         # already authed to sarpowsky/k8s-carbon-advisor
```

Merge the `feature/k8s-manifests` PR first, then `git pull` on `main` so `k8s/` exists
locally — step 5 applies those files.

## 1. Variables (edit PROJECT_ID, then paste the whole block)

```bash
export PROJECT_ID="k8scarbon"                 # <-- your GCP project id (ours: k8scarbon)
export REGION="europe-west3"
export AR_REPO="carbon-advisor"               # Artifact Registry repo name
export CLUSTER="carbon-advisor"               # GKE Autopilot cluster name
export GH_REPO="sarpowsky/k8s-carbon-advisor" # owner/repo, exactly
export SA_NAME="github-deployer"
export POOL_ID="github-pool"
export PROVIDER_ID="github-provider"

gcloud config set project "$PROJECT_ID"
export PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
export SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/carbon-advisor"
echo "project=$PROJECT_ID number=$PROJECT_NUMBER image=$IMAGE"
```

## 2. Enable APIs

```bash
gcloud services enable \
  artifactregistry.googleapis.com \
  container.googleapis.com \
  iamcredentials.googleapis.com \
  sts.googleapis.com
```

## 3. Artifact Registry (Docker repo in-region)

```bash
gcloud artifacts repositories create "$AR_REPO" \
  --repository-format=docker \
  --location="$REGION" \
  --description="Container images for the carbon-advisor service"
```

## 4. GKE Autopilot cluster (kick off first — it takes ~5–10 min)

Start this, then keep going with step 5 (WIF) while it provisions.

```bash
gcloud container clusters create-auto "$CLUSTER" --location="$REGION"
```

## 5. Workload Identity Federation

```bash
# 5a. Identity pool
gcloud iam workload-identity-pools create "$POOL_ID" \
  --location=global \
  --display-name="GitHub Actions pool"

# 5b. OIDC provider — the attribute-condition LOCKS this to your repo. Do NOT omit it:
#     without it, any GitHub repo on earth could impersonate your service account.
gcloud iam workload-identity-pools providers create-oidc "$PROVIDER_ID" \
  --location=global \
  --workload-identity-pool="$POOL_ID" \
  --display-name="GitHub OIDC provider" \
  --issuer-uri="https://token.actions.githubusercontent.com" \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
  --attribute-condition="assertion.repository == '${GH_REPO}'"

# 5c. Deploy service account
gcloud iam service-accounts create "$SA_NAME" \
  --display-name="GitHub Actions deployer"

# 5d. The two roles the deploy actually needs — push images, manage GKE workloads. Nothing more.
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/artifactregistry.writer"
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/container.developer"

# 5e. Let ONLY this repo (via the pool) impersonate the service account
export WIF_PRINCIPAL="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/attribute.repository/${GH_REPO}"
gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" \
  --role="roles/iam.workloadIdentityUser" \
  --member="$WIF_PRINCIPAL"

# 5f. The full provider resource name that cd.yml hands to google-github-actions/auth
export WIF_PROVIDER="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/providers/${PROVIDER_ID}"
echo "$WIF_PROVIDER"
```

## 6. Sanity check OUTSIDE Actions (never debug auth through a CI loop)

```bash
# Build + push manually — proves the registry + docker auth work.
gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet
docker build -t "${IMAGE}:manual" .
docker push  "${IMAGE}:manual"

# Wait for the cluster (step 4) to finish, then grab credentials.
gcloud container clusters get-credentials "$CLUSTER" --location "$REGION"
kubectl get nodes   # Autopilot: may show none until the first workload schedules — that's fine
```

### 6a. Create the Electricity Maps Secret (before the first apply)

The token is created out-of-band, once — **not** by CD, which stays credential-free WIF
(`cd.yml` holds no stored secrets). The Deployment reads it via an `optional: true`
`secretKeyRef`, so a missing Secret cannot stop a pod from starting: the pod simply degrades to
CSV yearly averages and `/forecast` returns 503 `live_forecast_disabled`.

```bash
# Read from .env — never paste the token into a shell that lands in history.
set -a && . ./.env && set +a
kubectl create secret generic electricity-maps \
  --from-literal=token="$ADVISOR_ELECTRICITY_MAPS_TOKEN" \
  --dry-run=client -o yaml | kubectl apply -f -   # idempotent: safe to re-run
```

The `--dry-run | apply` form is deliberate: plain `kubectl create secret` fails on re-run, which
is hostile in a runbook replayed after every cluster recreate. Because `optional: true` makes a
missing/typo'd Secret fail *silently* (pods still reach Running on CSV averages), prove the
Secret landed by checking the response's `source` field in the verification below — not merely
that pods are Running.

### 6b. Render and apply the bootstrap manifests

```bash
# First apply. The committed deployment.yaml carries a PLACEHOLDER image; render it to the
# real path just for this bootstrap apply. (After this, CD patches the image with `set image`
# — so do NOT blindly `kubectl apply -f k8s/deployment.yaml` again or you'll reset the running
# SHA back to the placeholder. That's the silent-drift trap.)
sed "s|REGION-docker.pkg.dev/PROJECT_ID/REPO/carbon-advisor:latest|${IMAGE}:manual|" \
  k8s/deployment.yaml | kubectl apply -f -
kubectl apply -f k8s/service.yaml -f k8s/hpa.yaml

kubectl rollout status deployment/carbon-advisor --timeout=180s
kubectl get pods -l app=carbon-advisor      # expect 2 Running

# Re-pushing :manual after a fix? The tag is mutable and the pull policy defaults to
# IfNotPresent, so the node happily re-runs the OLD cached layer and you debug a ghost.
# Roll by digest to force the real thing (this is why CD pins an immutable :<git-sha>):
#   DIGEST=$(gcloud artifacts docker images describe "${IMAGE}:manual" --format='value(image_summary.digest)')
#   kubectl set image deployment/carbon-advisor app="${IMAGE}@${DIGEST}"
kubectl port-forward svc/carbon-advisor 8080:80 &
sleep 2 && curl -s localhost:8080/health && echo

# Live-path check (§7 of docs/design-notes/live-path-in-pod.md). Behavior, not liveness:
# TR must report "source":"live" (a missing/typo'd Secret silently leaves it "yearly_average").
curl -s -X POST localhost:8080/analyze -H 'content-type: application/json' \
  -d '{"workload":{"source":"dataset","vm_id":"sample-0000"},"region":"TR"}' \
  | grep -o '"source":"[^"]*"'
curl -s -o /dev/null -w '%{http_code}\n' 'localhost:8080/forecast/TR?duration_hours=3'   # expect 200
kill %1   # stop the port-forward
```

## 7. Hand the values to GitHub (repo variables — no secrets, that's the WIF payoff)

```bash
gh variable set GCP_PROJECT_ID      --body "$PROJECT_ID"
gh variable set GCP_REGION          --body "$REGION"
gh variable set AR_REPO             --body "$AR_REPO"
gh variable set GKE_CLUSTER         --body "$CLUSTER"
gh variable set WIF_PROVIDER        --body "$WIF_PROVIDER"
gh variable set WIF_SERVICE_ACCOUNT --body "$SA_EMAIL"
gh variable list
```

Once all six are set and the manual deploy above is healthy, **merge the `feature/cd-pipeline`
PR**. The next push to `main` then builds → pushes → rolls the Deployment with zero manual
steps. Watch it: `kubectl get pods -w`.

## Cost hygiene (Day 5)

Autopilot + ClusterIP keeps cost near the free-tier. If the mentor demo is later, scale to
zero or delete the cluster — recreating from step 4 + `kubectl apply -f k8s/` takes minutes
and is itself a flex. Never leave a `LoadBalancer` running idle.

## Recreate from scratch (checklist)

After a cluster teardown, the one-time cloud plumbing (steps 1–5, WIF, repo variables) stays
intact; only the in-cluster pieces need replaying:

1. Step 4: `gcloud container clusters create-auto "$CLUSTER" --location="$REGION"`.
2. **§6a: recreate the `electricity-maps` Secret.** It does not survive cluster deletion, lives
   in GKE only (not git, not GitHub Actions), and is not created by CD — skip it and pods still
   start healthy, but `/forecast` silently returns 503 `live_forecast_disabled` and `/analyze`
   serves CSV yearly averages.
3. §6b: bootstrap apply of the rendered `deployment.yaml` + `service.yaml` + `hpa.yaml`.
4. Verify behavior per §7 of [`design-notes/live-path-in-pod.md`](design-notes/live-path-in-pod.md):
   `/analyze` for `TR` reports `source: live`, `/forecast/TR?duration_hours=3` returns 200.
   After that, every push to `main` rolls the Deployment via CD.
