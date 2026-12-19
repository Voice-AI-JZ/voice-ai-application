# AWS cloud-native migration: inventory, decisions, plan and acceptance criteria

> **Record of 2026-12-18/19.** Written while the AWS deployment was built inside the application repository. Since
> 2026-12-19, `infrastructure/`, `gitops/nonprod` and `gitops/production` are the separate repositories
> `voice-ai-infrastructure`, `voice-ai-gitops-nonprod` and `voice-ai-gitops-prod`, releases publish from `main`
> (`RELEASE_ENABLED`), and the cutover runbook was removed. Current state: [README](../../README.md),
> [docs/aws](../aws/README.md).

Scope: the branch
`feature/aws-cloud-native-migration` is **AWS-only**: Railway, Vercel and Neon deployment configuration is removed from
this branch. `main` keeps the Railway/Vercel production deployment untouched until an approved cutover.

Audited commit: **`16dd6d1d4222cd366d405406ab497a6ce626f87c`** (`main`, "Merge branch 'fix-search-and-keepalive'").

Operator documentation lives in [docs/aws/](../aws/README.md); this file is the planning record (inventory, decisions,
frozen acceptance criteria). Verification evidence: [docs/verification/aws-migration.md](../verification/aws-migration.md).

## 1. Inventory (verified against the source at the audited commit)

### 1.1 Deployable components

| Component | Entry point (verified) | Talks to | Storage | Scaling notes |
|---|---|---|---|---|
| **api** (FastAPI) | `uvicorn app.main:app` (`backend/Dockerfile` CMD, `WEB_CONCURRENCY` workers, `--timeout-keep-alive 75 --proxy-headers`) | Postgres (asyncpg pool 5+10 per process), Redis (presence, pub/sub, Lua, locks, rate limits), S3 (upload, presigned download), LiveKit server API (rooms, dispatch, tokens), OpenAI (embeddings/answers), Alloy (OTLP) | none (stateless; per-process socket registry) | horizontal; every process runs a deadline sweeper (Redis `ZREM` = exactly-one handler), a stale-call reaper (Redis lock), and a pub/sub relay |
| **voice** (LiveKit Agents 1.8.10) | `python -m app.workers.voice_agent start` (`cli.run_app(AgentServer)`) | LiveKit Cloud (WebSocket registration + media), Deepgram, ElevenLabs, OpenAI, api `/internal/*` over HTTP (`INTERNAL_API_BASE_URL`, `X-Internal-Token`), Redis (control pub/sub) | none | one job process per call (`num_idle_processes`=2 prewarmed); LiveKit `load_threshold` 0.7; worker HTTP server on **:8081** (`/` = 503 until registered or after >grace disconnect, `/worker` = JSON info) |
| **ingestion** (Celery) | `celery -A app.workers.celery_app worker -Q ingestion --concurrency 2` | Redis broker (`CELERY_BROKER_URL` or `REDIS_URL`), Postgres (psycopg), S3 (get), OpenAI embeddings, Redis pub/sub (status events) | none | `acks_late`, `reject_on_worker_lost`, `prefetch 1`, visibility timeout 3600 s, hard limit 1800 s, soft 1500 s, 3 retries, redelivery counter (2) in Redis |
| **dispatcher** (outbox) | `python -m app.workers.dispatcher` | Postgres (`FOR UPDATE SKIP LOCKED`), Redis broker (Celery publish, queue depth), Redis pub/sub, S3 (purge deleted documents) | none | several may run; at-least-once publish, idempotent handlers; SIGTERM handled (finishes the iteration); housekeeping purges rows, fails stuck versions |
| **release / migrations** | `python -m app.scripts.release` (`alembic upgrade head`; `SEED_DEMO_DATA=true` seeds demo data) | Postgres (DDL) | none | run once per release; no lock against concurrent runs (added, §2 D-12) |
| **alloy** (Grafana Alloy v1.22.0) | `infra/alloy/Dockerfile` (Railway image with baked config) | receives OTLP :4317/:4318; exports to Grafana Cloud OTLP gateway | file-backed sending queue on a volume (`otelcol.storage.file`) | single replica (volume) |
| **frontend** (React 19 + Vite 8 SPA) | Vercel build `npm run build` → `dist` (`frontend/vercel.json`: SPA rewrite + 3 headers) | api over HTTPS + `wss://…/ws`; LiveKit Cloud (browser media) | none | static; **single JS bundle** (no lazy chunks) |

Local-only, not deployed: `devstack` (multi-process dev runner), `docker-compose.yml` (Postgres+pgvector 16, Redis 7,
otel-lgtm, nginx LB). They stay unchanged.

### 1.2 HTTP surface (from the routers)

| Path | Owner | Public? |
|---|---|---|
| `/api/*` (auth, admin, business, receptionist, calls, handoff, documents, knowledge, me, realtime ticket, health) | api | yes |
| `/ws?ticket=…` (WebSocket, one-time 30 s ticket from `POST /api/realtime/ticket`) | api | yes |
| `/webhooks/livekit` (LiveKit-signed JWT over raw body, dedupe by event id) | api | yes (LiveKit Cloud calls it) |
| `/internal/calls/*`, `/internal/realtime/*`, `/internal/knowledge/*` (`X-Internal-Token`) | api | **no** — only the voice worker; on AWS it is not routed through the ALB at all |
| `/api/health` → `{status, database, redis, realtime, telemetry, process_id}`; 503 if DB, Redis or relay is down | api | yes |
| voice `:8081/` and `/worker` | voice | no |
| Alloy `:12345/-/ready` | alloy | no |

### 1.3 Redis usage (decides the ElastiCache mode)

Lua `EVAL` (presence, call end, worker-ready, handoff offer/accept/release — single key each, some read several keys),
`MULTI` pipelines (`INCR`+`EXPIRE NX` rate limits, presence), `SET NX EX` (webhook dedupe, reaper lock), sorted set of
deadlines, `PUBLISH`/`SUBSCRIBE`/`PSUBSCRIBE business:*` (WebSocket fan-out across api processes, voice control),
`SCAN` (presence gauges), Celery broker lists (`ingestion`) + `unacked` hash (visibility timeout). Pattern
subscriptions, `SCAN` and multi-key scripts are not cluster-safe ⇒ **cluster mode disabled**. Keys must never be
evicted (locks, routing records, broker) ⇒ `maxmemory-policy noeviction`. Redis is a coordination and messaging
dependency; pub/sub is not durable (clients re-fetch state on reconnect).

### 1.4 Configuration and secrets per process (from `app/config.py` and the deployment guide)

| Setting | api | voice | ingestion | dispatcher | migrate | secret? |
|---|:-:|:-:|:-:|:-:|:-:|:-:|
| `DATABASE_URL` | ✓ | | ✓ | ✓ | ✓ (migrator role) | yes |
| `REDIS_URL` / `CELERY_BROKER_URL` | ✓ | ✓ | ✓ | ✓ | | yes (auth token) |
| `JWT_SECRET`, `CORS_ORIGINS` | ✓ | | | | | JWT yes |
| `INTERNAL_API_TOKEN` | ✓ | ✓ | | | | yes |
| `INTERNAL_API_BASE_URL` | | ✓ | | | | no |
| `AWS_REGION`, `S3_BUCKET_NAME`, `S3_KEY_PREFIX` (+ static `AWS_ACCESS_KEY_ID/SECRET` today) | ✓ | | ✓ | ✓ | | keys yes → **removed** (Pod Identity) |
| `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `AGENT_NAME` | ✓ | ✓ | | | | key/secret yes |
| `OPENAI_API_KEY` | ✓ | ✓ | ✓ | | | yes |
| `DEEPGRAM_API_KEY`, `ELEVEN_API_KEY`, `ELEVEN_VOICE_ID`, `VOICE_LLM_*`, `VOICE_IDLE_PROCESSES` | | ✓ | | | | keys yes |
| `EMBEDDING_PROVIDER`, `LLM_PROVIDER` | ✓ | | ✓ | | | no |
| `OTEL_EXPORTER_OTLP_ENDPOINT`, `DEPLOYMENT_ENVIRONMENT` | ✓ | ✓ | ✓ | ✓ | | no |
| `GRAFANA_CLOUD_OTLP_ENDPOINT/INSTANCE_ID/API_TOKEN` | alloy only | | | | | token yes |

Production guard: `Settings.assert_production_ready` refuses to start the api without a strong `JWT_SECRET`,
`INTERNAL_API_TOKEN` and explicit `CORS_ORIGINS`, and the voice worker without `INTERNAL_API_TOKEN`.

### 1.5 Schema and migrations
Alembic 0001–0007: extensions `vector`, `btree_gist` (0001), identity, scheduling (exclusion constraint on slots),
documents + outbox, chunks (pgvector `vector(1536)` + full-text), calls, call hardening. All indexes are created in
the same transaction as their tables (no `CONCURRENTLY`; tables were empty). No downgrade is ever run automatically.

### 1.6 What existed for deployment
Railway (4 services from one Dockerfile + Alloy image, dashboard-configured, env blocks generated by
`app.scripts.deploy_env`), Vercel (`frontend/vercel.json`, `VITE_*` baked at build time), Neon (`app.scripts.neon_setup`,
`DB_POOLER_MODE=transaction`), AWS S3 via a static IAM user. **No GitHub Actions workflows existed.** No Helm,
Terraform or Kubernetes configuration existed.

## 2. Decisions (ADR summary; full record in [docs/aws/adr.md](../aws/adr.md))

| # | Decision | Why / trade-off |
|---|---|---|
| D-1 | Three logical repositories as directories here: app (repo root), `infrastructure/`, `gitops/`. The GitOps repository is split into **`gitops/nonprod`** and **`gitops/production`** | Prompt §27: non-prod automation must not be able to write production desired state. With one repository, a bot that may push dev changes to `main` could also push production. Two repositories give two credential domains. Each directory is publishable as its own repository (`scripts/publish-repos.sh`). |
| D-2 | Terraform layers per account: `bootstrap` (state bucket, GitHub OIDC provider, Terraform plan/apply roles; local state migrated to S3) → `foundation` (VPC, EKS, node groups, add-ons, ECR, CI roles) → `platform` (controllers, Argo CD, namespaces and baselines; needs the private API) → `data-<env>` (RDS, ElastiCache, S3, Secrets Manager containers, workload IAM, Pod Identity associations) | Each layer has its own state key; nothing re-creates non-prod infrastructure per namespace. AWS-only layers run on GitHub-hosted runners; `platform` runs on a VPC-connected runner. |
| D-3 | State: S3 bucket per account, versioned, KMS-encrypted, public access blocked, TLS-only policy, `use_lockfile = true` (no DynamoDB) | Native S3 locking is GA since Terraform 1.11. |
| D-4 | Account guard: every root sets `allowed_account_ids` and assumes an account-specific role | Running a production root with non-prod credentials fails before any API call. |
| D-5 | EKS 1.37 (in standard support; Cluster Autoscaler 1.37 chart), managed node groups (AL2023, amd64), access entries (no `aws-auth`), **private API endpoint** (production: private only; non-prod: private by default, optional allow-listed public access) | Admin and platform Terraform go through an SSM-managed admin host in the VPC that also serves as the self-hosted runner for `platform` and verification jobs. |
| D-6 | EKS Pod Identity for app (api, ingestion, dispatcher → S3 prefix only), ESO, LBC, Cluster Autoscaler, EBS CSI. The voice worker and the frontend get no AWS role | boto3 1.43 supports the Pod Identity container credential provider; static AWS keys are removed from all configuration. |
| D-7 | Secrets Manager per environment (`voiceai/<env>/<group>`). Terraform creates the containers; generated secrets (JWT, internal token, DB role passwords, Redis auth) are written with **ephemeral resources + write-only arguments** (never in state); provider keys are written by `infrastructure/scripts/populate-secrets.sh`. ESO **ClusterSecretStore per environment** (Terraform-owned, restricted to its namespace, assumes an env-specific role); the chart only creates `ExternalSecret`s; each workload gets its own Kubernetes Secret with only the keys it uses | Namespaced users cannot point a store at another environment's role; Argo CD AppProjects do not allow `SecretStore`/`ClusterSecretStore`. |
| D-8 | RDS PostgreSQL 16 (matches local/CI `pgvector:pg16`), `manage_master_user_password`, roles `voiceai_migrator` (owns schema, DDL) and `voiceai_app` (DML) created by `infrastructure/scripts/db-bootstrap.sh` (idempotent SQL, run from the admin host); extensions created by the master user; TLS `verify-full` with the RDS CA bundle baked into the image (checksum-pinned) | App never uses the master account; migrations never need superuser. |
| D-9 | ElastiCache **Valkey** (Redis-OSS-compatible), cluster mode disabled, TLS + AUTH token, `noeviction`; production: Multi-AZ replica + automatic failover and a **separate broker replication group** (`CELERY_BROKER_URL`); non-prod: one node, broker shares the instance (different isolation trade-off documented) | §1.3. The app already supports a separate broker. |
| D-10 | One backend image, separate Deployments per process; frontend image on `nginx-unprivileged`; Alloy = **pinned upstream image** + config in a ConfigMap (the Railway Alloy image is removed) | Same commands as today; independently scalable. |
| D-11 | Frontend same-origin: ALB routes `/api`, `/ws`, `/webhooks` to the api and everything else to the frontend; the bundle calls relative URLs; `runtime-config.js` (ConfigMap) carries non-secret settings (environment label, release). Assets immutable, `index.html`/`runtime-config.js` `no-cache`; ALB stickiness on the frontend target group + one reload on a failed asset load cover version skew during rollouts | One image for all environments; no CORS between frontend and API. |
| D-12 | Migrations: Argo CD **PreSync hook Job** running `python -m app.scripts.release` with the migrator credentials; Alembic takes a Postgres **advisory lock** and sets `lock_timeout`; demo seeding off in staging/production | Failure blocks the sync. ExternalSecret + ServiceAccount for the job are created in an earlier PreSync wave (hook resources with lower weights), so the first deployment has no cycle. |
| D-13 | Voice shutdown: SIGTERM → LiveKit `drain()` (worker reports `WS_FULL`, no new jobs; waits for active jobs up to `VOICE_DRAIN_TIMEOUT_S`) → exit. `terminationGracePeriodSeconds` = drain + 60 s; `tini` as PID 1 forwards the signal to the worker process only (job processes are not signalled); readiness = LiveKit registration (`:8081/`), liveness = `/worker` (does not fail on a LiveKit outage); Cluster Autoscaler must not evict voice pods (`safe-to-evict: false`) | Verified in the SDK source (`cli.py` drains on SIGTERM in `start` mode; `worker.py` default drain 3600 s). |
| D-14 | Argo CD per cluster (Terraform helm release, ClusterIP only, access by port-forward through SSM). AppProjects + Applications live in the GitOps repositories under `bootstrap/` and are **applied explicitly by an administrator** (not synced from Git); the `default` project is locked down. Environment directories contain a **chart snapshot + env values + generated release values** promoted in one commit | Prompt §17: atomic, reviewable releases; GitOps write access cannot widen what Argo CD may deploy. |
| D-15 | Verification without inbound access: Argo CD Notifications set a GitHub commit status (`argocd/<app>`) on the GitOps commit only after that revision synced (PostSync smoke Job included) and is Healthy; a `status`-triggered workflow records `verifications/<env>/<release>.json`; promotions require that record for the source environment | The gate is tied to the exact Git revision, not "currently Synced/Healthy". |
| D-16 | Build once in non-prod ECR (immutable tags = full commit SHA, scan on push, Trivy gate); production promotion copies by digest with `crane` into production ECR and fails on a digest mismatch | Prompt §24–26. |
| D-17 | Monitoring: existing OTel metrics + new release/k8s resource attributes; platform-level kube-state-metrics + cluster Alloy (pod restarts, CPU/memory, deployment health) → Grafana Cloud; CloudWatch alarms (Terraform) for RDS/ElastiCache; optional IAM role for Grafana Cloud's CloudWatch integration (ALB target health, RDS, ElastiCache) | Only metrics that are actually collected are documented as such. |

Out of scope (documented as future work): Argo Rollouts, Kargo, Karpenter, KEDA, service mesh, multi-arch images,
WAF, Security Groups for Pods, external-dns.

## 3. Implementation plan (phases → commits)

1. Inventory, decisions, acceptance criteria (this file).
2. Remove Railway/Vercel/Neon configuration; container and application readiness (backend/frontend Dockerfiles,
   same-origin frontend, runtime config, voice drain, graceful API shutdown, Redis TLS, pool sizing, migration lock,
   release identity, smoke-test module). Tests.
3. Helm chart `deploy/helm/voiceai` + per-environment example values; lint/render/schema validation.
4. Terraform bootstrap + reusable modules.
5. Terraform roots (non-prod: foundation, platform, data-dev/qa/staging; production: foundation, platform,
   data-production) incl. platform installation and Argo CD; validate/tflint/checkov; lock files.
6. GitOps repositories (nonprod, production): bootstrap projects/applications, environment directories, release
   tooling, workflows.
7. App CI + release (build, scan, push, manifest, dev update) workflows.
8. Promotion, production approval, cross-account image copy, verification records, rollback.
9. Local Kubernetes (kind) validation of the chart where feasible.
10. Documentation (operator guide, ADR, runbooks, implementation summary), security and failure-mode review.

## 4. Acceptance criteria (frozen at the planning commit; results go to the verification file)

- **AC-1 Inventory.** This file records the audited SHA, every deployable component with entry point, dependencies,
  storage, configuration, secrets and scaling notes (§1).
- **AC-2 AWS-only branch.** `frontend/vercel.json`, `infra/alloy/Dockerfile`, `app.scripts.deploy_env`,
  `app.scripts.neon_setup` and their tests are gone; `git grep -i "railway\|vercel\|neon"` finds nothing outside
  historical records (`docs/features`, `docs/verification`, `docs/plan`, `NEW-FIXES.md`) and the migration/cutover
  documentation.
- **AC-3 Backend image.** Base image pinned by digest; `tini` is PID 1 and forwards SIGTERM to the single child;
  non-root UID 10001; RDS CA bundle checksum-verified; the image builds and each command (api, voice, ingestion,
  dispatcher, release, smoke) starts its process (`--help`/import check where external services are needed).
- **AC-4 Frontend image.** Multi-stage, unprivileged nginx on 8080, SPA fallback, `assets/*` immutable for a year,
  `index.html` and `runtime-config.js` `no-cache`, security headers, `/healthz`; the same image serves two different
  runtime configurations without a rebuild (verified by running it twice).
- **AC-5 Application changes, tested.** Same-origin default URLs; WebSocket reconnect with jitter and state refresh
  after reconnect; `VOICE_DRAIN_TIMEOUT_S` reaches `AgentServer(drain_timeout=…)`; API graceful-shutdown timeout;
  `APP_RELEASE` in `/api/health` and the telemetry resource; Kubernetes resource attributes; `rediss://` works for
  redis-py and Celery (certificate verification on); DB pool sizes configurable; Alembic advisory lock and
  `lock_timeout`; static AWS keys optional and unused when absent (default credential chain = Pod Identity);
  smoke-test module with unit tests. Full backend suite and frontend Vitest suite pass.
- **AC-6 Helm chart.** `helm lint` clean; renders for dev, qa, staging and production; kubeconform (strict, with CRD
  schemas for ExternalSecret) passes; `values.schema.json` rejects images without a `sha256:` digest; separate
  workloads per process with independent replicas/resources/commands; PreSync migration hook with its own
  prerequisites; PostSync smoke hook; HPA for api; PDBs; NetworkPolicies; restricted security contexts; voice grace
  period ≥ drain timeout; no secret values in any values file.
- **AC-7 Local cluster.** In a kind cluster the chart installs with test Postgres/Redis: migration job completes,
  api/dispatcher/ingestion/frontend/alloy become Ready, the smoke job passes, and a rolling restart of the api keeps
  `/api/health` answering. If the machine cannot run it, the reason is recorded and the AC is marked blocked.
- **AC-8 Terraform.** `terraform fmt -check`, `init -backend=false` + `validate` pass for bootstrap and all 8 roots;
  TFLint passes; Checkov runs with every finding fixed or skipped inline with a reason; provider lock files committed
  for linux_amd64, darwin_arm64, windows_amd64; S3 backends use `use_lockfile = true`; `allowed_account_ids` on every
  AWS provider; no static credentials or secret values in Terraform files or tfvars examples.
- **AC-9 Ownership.** No Terraform resource manages application Deployments, Services or image versions; the
  ownership table (Terraform / Argo CD / controllers / autoscalers) is documented; node-group desired size and HPA
  replicas are not reset by Terraform/Argo CD.
- **AC-10 GitOps.** Both GitOps repositories contain AppProjects (restricted source repos, destinations, resource
  kinds), the four Applications, environment directories (chart snapshot, values, release values), validation
  scripts that render and schema-check every environment, and a locked `default` project.
- **AC-11 Release tooling.** Manifest generation, GitOps update, promotion with a monotonic-release guard,
  explicit rollback, verification records and cross-account digest check are implemented and unit-tested.
- **AC-12 Workflows.** actionlint and ShellCheck clean; third-party actions pinned to commit SHAs; least-privilege
  `permissions`; OIDC only (no AWS keys); pull-request workflows hold no AWS or production credentials; the release
  workflow validates the exact merged commit before publishing; production promotion exists only in the production
  GitOps repository behind the `production` environment and a reviewed pull request.
- **AC-13 Documentation.** The 30 topics of prompt §37, an ADR, runbooks (§32 list), an implementation summary and a
  final report, with Mermaid diagrams.
- **AC-14 No secrets.** A secret scan of the tracked files finds nothing.
- **AC-15 Regression.** Backend pytest, frontend Vitest and the Playwright e2e suite pass after the changes.
