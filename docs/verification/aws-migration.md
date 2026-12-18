# AWS migration — verification evidence

Acceptance criteria: [docs/plan/aws-migration.md §4](../plan/aws-migration.md) (frozen). This file records what was run,
on what, and the actual result. "Not run" and "blocked" are stated as such; nothing here was verified against real AWS
resources unless a line says so.

Environment of the local runs: Windows 11 laptop (8 GB RAM), Docker Desktop 29.9.3, Terraform 1.17.3, Helm 4.1.3,
TFLint 0.66.0, Checkov 3.4.15, ShellCheck 0.12.0, actionlint 1.7.12, kind 0.33.0.

## AC-2 AWS-only branch
Removed: `frontend/vercel.json`, `infra/alloy/Dockerfile` (Railway image), `backend/app/scripts/deploy_env.py`
(Railway/Vercel variable blocks), `backend/app/scripts/neon_setup.py`, the `--neon` option of `set_password`, the
`NEON_DATABASE_URL`/Grafana-Cloud settings that only those scripts read, and their tests. `infra/alloy/config.alloy`
moved to `deploy/helm/voiceai/files/config.alloy` (Kubernetes wording, IPv4 listen address, configurable queue size).

## AC-3 Backend image (`docker build backend`, 2026-12-18)
- Base images pinned by digest: `python:3.12.16-slim-trixie@sha256:5b5fe805…`, `ghcr.io/astral-sh/uv:0.11.28@sha256:0f36cb93…`.
- RDS CA bundle added with `ADD --checksum=sha256:90a6f1a7…` (174 560 bytes, 114 certificates); `PGSSLROOTCERT` points at it.
- `PID 1 = /usr/bin/tini -- …`; `id` → `uid=10001(appuser)`.
- Entry points: `celery -A app.workers.celery_app inspect --help` OK; `python -m app.scripts.smoke --help` OK; imports of
  dispatcher, release and ingestion OK; `python -m app.workers.voice_agent --help` without secrets stops with
  "Refusing to start with insecure production settings: INTERNAL_API_TOKEN …" (the production guard, as intended).
- API on a **read-only root filesystem** (`--read-only`, tmpfs `/tmp` and `$HOME`) against the local Postgres/Redis:
  `/api/health` → `{"status":"ok","database":"ok","redis":"ok","realtime":"ok","telemetry":"off",…,"release":"r1-imagecheck"}`.
  Finding: with `$HOME` not writable for uid 10001, asyncpg's `sslmode=prefer` probe of `~/.postgresql/postgresql.key`
  raised `PermissionError` and the database check failed → the chart mounts an emptyDir at `/home/appuser`.
- `docker stop` (SIGTERM → tini → uvicorn): "Shutting down → Waiting for application shutdown → Application shutdown
  complete → Finished server process" in 1 s; exit code 143 (uvicorn re-raises the signal after a clean shutdown).
- **Voice worker against the real LiveKit Cloud project** (throwaway agent name `voiceai-image-check-drain`,
  `VOICE_DRAIN_TIMEOUT_S=120`, read-only root filesystem): `:8081/` returned 200 after ≈20 s (after `registered worker`);
  `/worker` → `{"worker_type":"JT_ROOM","agent_name":"voiceai-image-check-drain","sdk_version":"1.8.10",…}`;
  `docker stop` → log `draining worker … "timeout": 120` → `shutting down worker` → exit 0 after 3 s (no active job).
  Not yet verified here: a drain while a call is active (see AC-7).

## AC-4 Frontend image (`docker build frontend`, 82.8 MB)
Base images pinned by digest (`node:22.24.0-alpine@sha256:83d923b3…`, `nginxinc/nginx-unprivileged:1.29.8-alpine@sha256:0c79d56a…`).
Ran the **same image twice** read-only (tmpfs `/tmp`, `/var/cache/nginx`) with two different `runtime-config.js` mounts:
- `:18081/runtime-config.js` → `{"environment":"dev","release":"r1-aaaaaaa"}`, `:18082` → `{"environment":"qa","release":"r2-bbbbbbb"}`;
  both `Cache-Control: no-cache`, `X-Content-Type-Options: nosniff`.
- SPA route `/business/documents` → 200 (shell), `Cache-Control: no-cache`, `X-Frame-Options: DENY`,
  `Permissions-Policy: microphone=(self), camera=(), geolocation=()`.
- `/assets/index-C_IRnOuZ.js` → `Cache-Control: public, max-age=31536000, immutable`; a missing asset → 404 (not the shell).
- `/healthz` → `ok`; `id` → `uid=101(nginx)`.

## AC-5 Application changes
Frontend: `npx tsc --noEmit` clean; Vitest 23 passed (5 new: URL resolution, jittered backoff).
Backend (new tests): `tests/unit/test_smoke.py` (14), `tests/unit/test_aws_readiness.py` (celery/redis TLS, drain timeout,
seed refusal, synthetic account, dispatcher heartbeat), `tests/integration/test_migration_lock.py` (a second
`alembic upgrade` waits on the advisory lock; a migration blocked by a table lock fails with "lock timeout" within
`MIGRATION_LOCK_TIMEOUT` instead of queueing), `tests/api/test_health.py` (release field; liveness independent of Redis).

## AC-6 Helm chart (`deploy/helm/voiceai`)
- `helm lint` with `ci/release.yaml` + `ci/<env>-values.yaml`: 1 chart linted, 0 failed — dev, qa, staging, production.
- `helm template` renders 45 (non-prod) / 49 (production: PDBs, separate broker) resources per environment.
- kubeconform v0.7.0 `-strict -kubernetes-version 1.33.0` with the datree CRD catalog (ExternalSecret
  `external-secrets.io/v1`): **184 resources, Valid 184, Invalid 0, Errors 0, Skipped 0**.
- Checkov 3.4.15 (`--framework kubernetes`) per environment: **Passed 732, Failed 0, Skipped 13**; every skip is an
  annotation with its reason (secrets as env vars by design; no probes on the Celery worker; the smoke Job's read-only
  token; image-defined UIDs for nginx 101 and Alloy 473).
- `values.schema.json` refuses: a digest of `latest` ("does not match pattern '^sha256:[a-f0-9]{64}$'"), an empty
  release id, an unknown environment; the template refuses an Ingress without a certificate ARN.
- `deploy/helm/voiceai/tests/test_chart.py`: **54 passed** (one process per pod, digests, hardened security contexts,
  per-workload secret keys and `voiceai/<env>/` scoping, PreSync prerequisites at a lower wave, production never seeds,
  voice grace ≥ drain + 15 s with `maxSurge 1/maxUnavailable 0`, ingestion grace ≥ 1800 s, API preStop + graceful
  shutdown < grace, HPA owns replicas, exact ALB paths without `/internal`, network-policy peers, Pod Identity egress,
  Alloy queue on the retained encrypted volume, release id in pods and runtime config).

## AC-8 Terraform (`infrastructure/`)
Versions verified against the registries on 2026-12-18: Terraform 1.17.3; providers aws 6.75.0, helm 3.3.0,
random 3.9.1 (+ cloudinit/null/time/tls via the EKS module, locked); modules vpc 6.9.0, eks 21.30.2, rds 7.2.2,
s3-bucket 5.18.0, iam 6.12.0, ecr 3.2.1. EKS 1.37 is in standard support (AWS docs, 2026-12-18). Module interfaces were
read from the downloaded module sources (e.g. eks `addons.pod_identity_association`, node group `desired_size` in
`ignore_changes`, iam-role `enable_github_oidc`); the provider schema confirmed the write-only arguments
`secret_string_wo`, `auth_token_wo`, `password_wo` and the ephemeral `random_password`. The ElastiCache module (1.11.2)
lacks `auth_token_wo`, so that module uses provider resources.
- `terraform fmt -check -recursive`: clean.
- `terraform init -backend=false` + `validate`: **12/12 modules and 10/10 roots "Success! The configuration is valid."**
  (re-checked with `-lockfile=readonly` after locking).
- Lock files: built from a local provider mirror (`terraform providers mirror` + `providers lock -fs-mirror`), every
  root has `h1:` hashes for linux_amd64, darwin_arm64 and windows_amd64 per provider plus the registry `zh:` hashes.
- TFLint 0.66.0 with the terraform (recommended) and AWS 0.50.0 rulesets, `--recursive`: 11 unused-declaration
  warnings found and fixed → **0 issues**.
- Checkov 3.4.15 (`--framework terraform`): first run 467 passed / 44 failed; fixed (explicit KMS key policies) or
  skipped inline with a reason (module-attached security group, write-only AUTH token invisible to the check, Multi-AZ
  only in production, Describe* without resource-level IAM, key-policy `*` = the key, rotation by version counters,
  registry modules pinned by version instead of commit hash) → **494 passed, 0 failed**.
- ShellCheck 0.12.0 on `infrastructure/scripts/*.sh`: clean. actionlint 1.7.12 on the infrastructure workflows: clean.
- **Database role model tested on PostgreSQL 16 (pgvector image)**: a database migrated as the superuser (simulating a
  restore owned by the master), `db-bootstrap.sql` run twice (idempotent): 15 tables handed to `voiceai_migrator`;
  as migrator `alembic upgrade head` and DDL work; as `voiceai_app` the seed script (inserts + sequences), `/api/health`
  and a login work, while CREATE TABLE, ALTER TABLE, DROP TABLE, TRUNCATE and CREATE EXTENSION are refused
  (`InsufficientPrivilege`), and default privileges reach tables the migrator creates later. Not verified here:
  the same on RDS (rds_superuser instead of superuser; `GRANT voiceai_migrator TO <master>` covers ownership changes).
- Not run: `terraform plan`/`apply` (no AWS credentials or approval to create billable resources).

## AC-9 Ownership
No Terraform resource creates Deployments, Services, Ingresses or images of the application (`grep -r
"kubernetes_deployment\|kubernetes_service\|helm_release.*voiceai" infrastructure` finds only the platform charts).
Node-group `desired_size` is ignored after creation (eks module `lifecycle.ignore_changes`), the API Deployment omits
`replicas` while its HPA is enabled, and the Argo CD Applications ignore `/spec/replicas`.

## AC-10 / AC-11 GitOps repositories and release tooling (`gitops/nonprod`, `gitops/production`)
- `scripts/releasectl.py` and `scripts/verification.py` are byte-identical in both repositories (`cmp`).
- Tool tests: **12 passed** in each repository (immutable publish and idempotent retry, refusal of a different
  artifact under the same id, manifest validation, promotion only with verification evidence of the source
  environment, refusal of an older release, rollback only to a release verified in that environment, detection of
  hand-edited charts/release values, production import with rewritten registries and unchanged digests, CLI exit codes;
  verification only from a successful status on the commit that deployed the release, newest status wins, wait
  succeeds/fails/times out).
- End-to-end on throwaway copies: the real chart published as `r12-0123456` into dev; promotion to qa refused without
  evidence ("no verification record in dev"), accepted with it; promoted to staging; imported into the production
  repository with production registries (digests unchanged) and deployed. `scripts/validate.sh`: non-prod
  "consistent: dev, qa, staging", 3 environments rendered, Checkov 732 passed / 0 failed each; production 1 rendered,
  Checkov 732 / 0. kubeconform (strict, with the Argo CD CRD schemas) over the 4 rendered environments and both
  bootstrap directories (AppProjects, Applications, locked default project): **192 resources, 192 valid**.
- actionlint + ShellCheck: clean on both repositories' workflows and scripts.

## AC-12 Workflows (application repository)
- `.github/workflows/ci.yaml` (PRs, main, `workflow_call`): ruff lint + format check, full pytest with docker-compose
  Postgres/Redis and dummy LiveKit credentials (verified locally: the 31 call/webhook/handoff tests pass with an empty
  secrets file and dummy LiveKit values), frontend typecheck/Vitest/build, Playwright against `devstack --e2e` with a
  LiveKit dev server and a moto S3 server, chart validation + chart/GitOps tool tests + copy check, actionlint +
  ShellCheck, image builds with Trivy gates.
- `.github/workflows/release.yaml` (push to main, dispatch; publishing only with `RELEASE_ENABLED=true`): reuses CI on the
  exact commit → build/scan/push with immutable SHA tags (re-runs verify the existing image's revision label) →
  release manifest → GitOps dev deployment through the bot App with retries → waits for `argocd/voiceai-dev`.
- actionlint 1.7.12 (with ShellCheck integration) on all workflows of the four repositories: clean. All third-party
  actions pinned to commit SHAs (17 actions, tags resolved through the GitHub API on 2026-12-18).
- Trivy 0.77.0 on a snapshot of the tracked files (`fs`, vuln+secret+misconfig, HIGH/CRITICAL, fixable): **no secrets**,
  no misconfigurations in the Dockerfiles and Argo CD manifests; one HIGH in `dnspython 2.9.1` → upgraded to 2.9.2
  (`uv lock --upgrade-package dnspython`).
- Trivy on the images: first scan backend 0 CRITICAL / 11 HIGH (Debian packages with published fixes), frontend
  1 CRITICAL (brotli) / 76 HIGH (Alpine packages with fixes newer than the base image) → both images now upgrade OS
  packages at build time (base still pinned by digest) → rescan: **backend 0, frontend 0** fixable HIGH/CRITICAL.
