# Dockerfile — multi-stage build for the Kubernetes Resource & Carbon Advisor.
#
# Two stages so the final image ships only what it needs to *run*:
#   builder  — has pip + build tooling, resolves the pinned deps into a venv.
#   runtime  — fresh slim base, copies just that venv + the app source. No pip,
#              no compilers, no tests/scripts/docs. Smaller image = smaller attack
#              surface and faster pod pulls (visibly faster HPA scale-up on Day 5).

# ---------- builder ----------
FROM python:3.12-slim AS builder

# PIP_NO_CACHE_DIR: don't keep pip's download cache (we throw this stage away).
# PYTHONDONTWRITEBYTECODE: no .pyc clutter in the venv we copy forward.
ENV PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

# Build the deps into an isolated venv we can lift wholesale into the runtime
# stage. Putting the venv on PATH means `pip` below targets it, not the system.
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# binutils gives us `strip` to shed debug symbols from the compiled libs below.
# It lives only in this throwaway builder stage — it never reaches the final image.
RUN apt-get update \
 && apt-get install -y --no-install-recommends binutils \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /src
# pyproject holds the exact pins (single source of truth); app/ is needed because
# hatchling builds the wheel from it. Install the project to resolve [dependencies],
# then drop our own package: the app ships as plain source in the runtime stage, so
# the venv should carry third-party deps ONLY — no duplicate `app` in site-packages
# to shadow the copied source at runtime.
COPY pyproject.toml ./
COPY app ./app
RUN pip install --upgrade pip \
 && pip install . \
 && pip uninstall -y k8s-carbon-advisor \
 # Slim the venv to runtime essentials. pandas + numpy dominate the image, so the
 # wins here are real: drop pip/wheel (the container never installs anything), the
 # bundled pytest suites (~50 MB in pandas/numpy), and debug symbols from the .so
 # extensions. .pyc bytecode is kept on purpose — it makes pod cold-start faster,
 # which shows up as quicker HPA scale-up on Day 5.
 && rm -rf /opt/venv/lib/python3.12/site-packages/pip \
           /opt/venv/lib/python3.12/site-packages/pip-*.dist-info \
           /opt/venv/lib/python3.12/site-packages/wheel \
           /opt/venv/lib/python3.12/site-packages/wheel-*.dist-info \
 && find /opt/venv -type d -name tests -prune -exec rm -rf {} + \
 && find /opt/venv -name "*.so*" -type f -exec strip --strip-unneeded {} +

# ---------- runtime ----------
FROM python:3.12-slim AS runtime

# Least privilege: never run the server as root. A dedicated system user with no
# login shell owns the process; if the app is compromised it has no host power.
# The UID is pinned numerically because the kubelet checks `runAsNonRoot` BEFORE the
# container starts — it never reads /etc/passwd, so a name-only `USER app` is
# unverifiable and the pod dies with CreateContainerConfigError. 10001 sits above the
# distro's system range, so it can't collide with a base-image user.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

# PYTHONUNBUFFERED: flush stdout/stderr immediately so `kubectl logs` is live.
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Prebuilt third-party deps from the builder stage. Nothing else from it survives.
COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
# Runtime code + bundled CSVs only. WORKDIR is /app and the package lands at
# /app/app, so config.py's relative data_dir ("app/data") resolves to
# /app/app/data. tests/, scripts/, docs/, .git are excluded via .dockerignore.
COPY app ./app

# Numeric, not `app` — see the useradd note above. Same user either way; only this
# form is verifiable by the kubelet's runAsNonRoot admission check.
USER 10001
EXPOSE 8000

# K8s liveness/readiness probes supersede this in-cluster, but it makes container
# health visible to plain `docker ps` locally. Uses stdlib (no curl in slim).
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/health').status==200 else 1)"

# One uvicorn worker per container on purpose: we scale out with pod replicas via
# the HPA (the whole point of the week), not with in-process workers.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
