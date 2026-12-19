# syntax=docker/dockerfile:1.7
# One backend image for every Python process. Kubernetes runs each as its own Deployment/Job with its own command
# (deploy/helm/voiceai); the CMD below is only the default (the API) for `docker run`:
#   api         uvicorn app.main:app ...                                   (this CMD)
#   voice       python -m app.workers.voice_agent start
#   ingestion   celery -A app.workers.celery_app worker -Q ingestion --concurrency 2 --loglevel INFO
#   dispatcher  python -m app.workers.dispatcher
#   migrations  python -m app.scripts.release                              (Argo CD PreSync hook)
#   smoke       python -m app.scripts.smoke                                (Argo CD PostSync hook)
#
# Base images are pinned by digest (update both tag and digest together; Dependabot/Renovate can do this).
ARG PYTHON_IMAGE=python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.28@sha256:0f36cb9361a3346885ca3677e3767016687b5a170c1a6b88465ec14aefec90aa

FROM ${UV_IMAGE} AS uv

# ---------- build: resolve the locked environment ----------
FROM ${PYTHON_IMAGE} AS build
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_HTTP_TIMEOUT=300 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
COPY --from=uv /uv /bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
# Exactly the versions in uv.lock, without the dev group (pytest, moto, ruff).
RUN uv sync --frozen --no-dev --no-install-project

# ---------- runtime ----------
FROM ${PYTHON_IMAGE} AS runtime

# tini: PID 1 that forwards SIGTERM to the one child process (not to its process group), so uvicorn, Celery and the
#       LiveKit worker run their own graceful shutdown while LiveKit's per-call job processes are left to finish, and
#       reaps orphaned processes. libgomp1: onnxruntime (Silero VAD in the voice worker).
# apt-get upgrade: Debian security fixes released after the pinned base image was built (CI scans the result).
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends tini libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# Amazon RDS certificate authorities, so Postgres connections can use sslmode=verify-full (PGSSLROOTCERT below).
# The checksum makes the build fail rather than trust a changed file; update it when AWS publishes a new bundle.
ADD --checksum=sha256:90a6f1a7978a1b1b096dca6c57511ca48d3b8cf052f8e704baf358f34ea2f21b \
    https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem /etc/ssl/certs/rds-global-bundle.pem
RUN chmod 0644 /etc/ssl/certs/rds-global-bundle.pem

WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

# Code and venv stay root-owned and read-only for the app user; caches (e.g. model downloads) go to $HOME, which the
# Kubernetes manifests mount as an emptyDir when the root filesystem is read-only.
RUN useradd --create-home --uid 10001 --user-group appuser
USER 10001:10001

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production \
    PGSSLROOTCERT=/etc/ssl/certs/rds-global-bundle.pem \
    PORT=8000

EXPOSE 8000
ENTRYPOINT ["/usr/bin/tini", "--"]
# --timeout-keep-alive: longer than any client keeps an idle connection (the voice worker 5 s, the ALB 60-120 s), so the
# server never closes one in the instant a request is sent on it (tests/integration/test_keepalive.py).
# --timeout-graceful-shutdown: on SIGTERM, open WebSockets get this long before they are closed (clients reconnect).
# --proxy-headers trusts X-Forwarded-* only from FORWARDED_ALLOW_IPS (uvicorn's environment variable; the Helm chart
# sets the VPC CIDR so the ALB's X-Forwarded-For yields the real client address).
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers ${WEB_CONCURRENCY:-1} --timeout-keep-alive 75 --timeout-graceful-shutdown ${GRACEFUL_SHUTDOWN_S:-20} --proxy-headers"]
