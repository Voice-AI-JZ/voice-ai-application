# Implementation summary (branch `feature/aws-cloud-native-migration`, audited base `16dd6d1`)

> **Record of 2026-12-18/19.** Written while the AWS deployment was built inside the application repository. Since
> 2026-12-19, `infrastructure/`, `gitops/nonprod` and `gitops/production` are the separate repositories
> `voice-ai-infrastructure`, `voice-ai-gitops-nonprod` and `voice-ai-gitops-prod`, releases publish from `main`
> (`RELEASE_ENABLED`), and the cutover runbook was removed. Current state: [README](../../README.md),
> [docs/aws](../aws/README.md).

## Application changes (behaviour)
| File | Change | Why |
|---|---|---|
| `backend/app/config.py` | `APP_RELEASE`, `VOICE_DRAIN_TIMEOUT_S`, `DB_POOL_SIZE`/`DB_MAX_OVERFLOW`; Neon/Grafana-Cloud deploy settings removed; `OPERATOR_ONLY_KEYS` | release identity, drain control, connection budgeting; AWS-only branch |
| `backend/app/db.py` | pool sizes from settings (async and sync engines) | connection budget per workload |
| `backend/app/api/health.py` | `release` in `/api/health`; new `/api/health/live` (no dependency checks) | deployment gate cannot pass on old pods; liveness must not restart on DB/Redis outages |
| `backend/app/workers/voice_agent/agent.py` | `AgentServer(drain_timeout=…)` | voice draining aligned with the pod grace period |
| `backend/app/workers/celery_app.py` | `broker_use_ssl` for `rediss://` | ElastiCache in-transit encryption with certificate verification |
| `backend/app/workers/dispatcher.py` | optional heartbeat file (`DISPATCHER_HEARTBEAT_FILE`) | dependency-free liveness probe |
| `backend/alembic/env.py` | Postgres advisory lock + `lock_timeout` (`MIGRATION_LOCK_TIMEOUT`) | no concurrent migrations; no queueing behind table locks |
| `backend/app/scripts/release.py` | refuses demo seeding when `DEPLOYMENT_ENVIRONMENT=production`; creates/repairs the synthetic monitoring account | PreSync Job; smoke tests without customer data |
| `backend/app/scripts/smoke.py` (new) | post-deployment checks: rollout digests, health/release, frontend, auth, WebSocket, telemetry, documents pipeline, synthetic call | PostSync smoke Job |
| `backend/app/telemetry/setup.py` | resource: `service.version` = release, `vcs.ref.head.revision`, `k8s.*`, `cloud.platform=aws_eks` (Railway attributes removed) | environment and release in all telemetry |
| `backend/app/scripts/set_password.py` | `--neon` removed | AWS-only |
| `backend/app/scripts/deploy_env.py`, `neon_setup.py` | **deleted** | Railway/Vercel/Neon tooling |
| `frontend/src/lib/config.ts` | same-origin default URLs, runtime config (`window.__VOICEAI_CONFIG__`) | one image for all environments |
| `frontend/index.html`, `frontend/public/runtime-config.js` | runtime config script; reload once on a failed hashed-asset load | version skew during rollouts |
| `frontend/src/realtime/RealtimeProvider.tsx` | jittered backoff; `connection.resumed` event | reconnect storms; missed pub/sub events |
| `AppointmentsPage`, `DocumentsPage`, `BusinessWorkspace`, `ReceptionistCallContext` | re-fetch state on `connection.resumed` | recovery after WebSocket drops |
| `frontend/vercel.json`, `infra/alloy/Dockerfile` | **deleted** | Vercel/Railway |
| `infra/grafana/*` | wording (Kubernetes instead of Railway); dashboards regenerated | |
| `backend/**` (64 files) | `ruff format` only (separate commit) | CI enforces formatting |
| `backend/uv.lock` | dnspython 2.9.1 → 2.9.2 | fixable HIGH CVE |

## Containers
`backend/Dockerfile` (multi-stage, digest-pinned base, tini PID 1, uid 10001, RDS CA bundle with checksum, OS security
updates, default CMD with graceful shutdown); `frontend/Dockerfile`, `frontend/nginx/*`, `frontend/.dockerignore` (new:
nginx-unprivileged, SPA routing, cache and security headers, `/healthz`).

## New directories
| Path | Content |
|---|---|
| `deploy/helm/voiceai/` | chart: `Chart.yaml`, `values.yaml`, `values.schema.json`, `files/config.alloy`, templates (`_helpers.tpl`, `configmaps`, `externalsecrets`, `serviceaccounts`, `api`, `frontend`, `voice`, `workers`, `alloy`, `ingress`, `networkpolicies`, `jobs`), `ci/` values for 4 environments, `tests/test_chart.py`, `README.md` |
| `deploy/scripts/validate-chart.sh` | lint/render/kubeconform/checkov |
| `.github/workflows/ci.yaml`, `release.yaml` | CI and release |
| `infrastructure/` | `modules/` (12), `live/` (10 roots), `charts/platform-baseline/`, `scripts/` (bootstrap, account guard, secrets, db-bootstrap, runner), `.github/workflows/` (checks, deploy), `.tflint.hcl`, `.checkov.yaml`, `README.md` |
| `gitops/nonprod/`, `gitops/production/` | bootstrap (AppProjects, locked default project, Applications, apply script), environment values, `scripts/` (releasectl, verification, validate, tests), workflows (validate, promote / promote-production, deployment-status), CODEOWNERS, README |
| `scripts/publish-repos.sh` | create the three repositories locally |
| `infrastructure/scripts/teardown-workloads.sh` | remove the workloads, ALBs and volumes of a cluster before its layers are destroyed |
| `docs/aws/` | operator documentation (this directory; `setup-guide.md` is the end-to-end setup, run and teardown) |
| `docs/plan/aws-migration.md`, `docs/verification/aws-migration.md` | plan + frozen acceptance criteria; evidence |
| `.trivyignore` | accepted Trivy findings (empty) |

## Tests added
`tests/unit/test_smoke.py`, `tests/unit/test_aws_readiness.py`, `tests/integration/test_migration_lock.py`,
health tests in `tests/api/test_health.py`, updated `test_telemetry.py`/`test_deploy_config.py`/`test_config.py`,
`frontend/src/lib/config.test.ts`, `deploy/helm/voiceai/tests/test_chart.py`,
`gitops/*/scripts/tests/test_releasectl.py`, `test_verification.py`.
