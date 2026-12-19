# AWS migration — verification evidence

> **Record of 2026-12-18/19.** Written while the AWS deployment was built inside the application repository. Since
> 2026-12-19, `infrastructure/`, `gitops/nonprod` and `gitops/production` are the separate repositories
> `voice-ai-infrastructure`, `voice-ai-gitops-nonprod` and `voice-ai-gitops-prod`, releases publish from `main`
> (`RELEASE_ENABLED`), and the cutover runbook was removed. Current state: [README](../../README.md),
> [docs/aws](../aws/README.md).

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

## AC-7 Local Kubernetes cluster (kind 0.33, Kubernetes **1.37.0**, 2026-12-18)
Setup: single-node kind cluster with a local registry (images pulled **by digest**, as on EKS); stand-ins in namespace
`deps`: `pgvector/pgvector:pg16` (roles created with the real `db-bootstrap.sql`), Redis 7 (`noeviction`), a moto S3
server, and an nginx router with the Ingress's path rules (`/api`, `/ws`, `/webhooks` → api, `/` → frontend).
Application namespace `dev` with Pod Security `restricted` enforced; Secrets created by hand (no ESO on kind);
`networkPolicy`, `ingress` and the HPA disabled (no VPC CNI/ALB/metrics on kind); Alloy on the `standard` StorageClass.

**Bugs the cluster run found (fixed, with tests):**
1. `values.schema.json` refused a registry with a port (`localhost:5001/…`); the repository rule now refuses only `@` and
   a `:tag` in the last path segment (chart tests for both).
2. **First-sync cycle**: the PreSync migration Job read the `voiceai-config` ConfigMap, which on a first sync does not
   exist yet (Sync phase) → `CreateContainerConfigError`. The Job now uses only its PreSync Secret and inline values; a
   chart test asserts the PreSync Job references nothing outside the PreSync phase.
3. The smoke `telemetry` check failed fast on `failing`, a state that persists after a collector restart until each
   signal exports again; it now generates traced traffic and waits (only `off` is final).
4. The smoke `call` check never joined the room, but the agent is dispatched through the caller's token
   (`RoomAgentDispatch`): it now joins as the caller (LiveKit RTC SDK) before waiting (unit-tested).
5. Alloy restarted on every release (version label in its pod template) and its probes used the 1 s default timeout,
   which failed under load → no version label on the collector's template, explicit probe timeouts (chart tests).

**Release r1 (install):** migration Job (PreSync/pre-install hook, migrator role): "Migrations complete", demo seed,
"Synthetic monitoring account: created"; all workloads Ready; Alloy's PVC bound. Smoke Job: rollout, health, frontend,
auth, websocket, documents **PASS**; telemetry FAIL (bug 3, Alloy started after the API).

**Release r2 (upgrade to a new backend digest, release id `r2-89abcde`):** PreSync migration (no-op) → rolling update of
api, frontend, ingestion, dispatcher (new pods next to old ones, `maxUnavailable 0`) → PostSync smoke:
```
PASS  rollout       0.46s  6 containers on the expected digests
PASS  health        0.24s  6 answers from 2 API processes
PASS  frontend      0.03s  SPA shell and runtime configuration served
PASS  auth          2.62s  signed in as the synthetic monitoring account
PASS  websocket     1.50s  connection.ready received
PASS  telemetry     0.01s  OTLP export to the collector works
PASS  documents    13.12s  upload → outbox → ingestion → search → delete
SMOKE_RESULT {"release": "r2-89abcde", "passed": [...7 checks...], "failed": []}
```
`helm history`: revision 2 "Upgrade complete". Running pods' `imageID` = `localhost:5001/voiceai/backend@sha256:592217af…`
(the digest the rollout check compares). API pods: uid 10001, read-only root filesystem, no ServiceAccount token.
**Availability during the rollout**: a probe pod requested `/api/health/live` through the router every 0.5 s from
12:49:24 to 12:52:42 (rollout 12:51:00–12:52:04): **252 ok, 0 failures during the rollout**; 2 client timeouts (2 s) at
12:50:00 and 12:50:23, during the migration hook and before any pod was replaced, while the host was out of memory.

**Voice worker on Kubernetes:** scaled to 1 with the real LiveKit Cloud project (agent `voiceai-kind-test`): PID 1
`/usr/bin/tini -- python -m app.workers.voice_agent start`, uid 10001, `terminationGracePeriodSeconds` 120 (drain 60 +
margin 60), log "registered worker", Ready only after registration. **Not verified on kind**: a synthetic call and a
drain with an active call — the laptop (8 GB, 357–843 MB free) could not start LiveKit job processes in time ("process is
unresponsive", "error initializing process"), so no job ran. The drain itself was verified in the container test (AC-3)
without an active call. Network policies, ExternalSecrets, the ALB and Pod Identity need EKS and were not exercised.

## AC-13 Documentation
`docs/aws/`: README (architecture diagram, repository structure, first non-prod environment and production promotion
step by step), adr, ownership, accounts-and-iam, terraform, secrets, github, argocd, ci-cd, operations (network flows,
migrations/expand-contract, voice and Celery shutdown, connection budget, scaling, load-test procedure), verification,
observability, runbooks (rollback, 15 failure procedures, DR), cutover, cost, security, future (Argo Rollouts, Kargo,
KEDA, Karpenter), implementation-summary, final-report; Mermaid diagrams in README, terraform, ci-cd, operations.
All cross-references between documents, code comments and charts resolve (checked with a grep over `docs/aws/*.md`).

## AC-14 No secrets
Trivy `fs --scanners secret` over a snapshot of every tracked and new file (517 files): **no secrets found**.
`deploy/helm/voiceai/tests` asserts that rendered manifests contain no Secret objects and no key-like strings.

## AC-15 Regression (final code, 2026-12-18)
- Backend: `pytest` → **409 passed**, 7 deselected (live provider markers, as before), 325 s.
- Frontend: `tsc --noEmit` clean; Vitest **23 passed** (8 files); `npm run build` succeeds (bundle + `runtime-config.js`).
- Playwright against `devstack --e2e`: **18 passed, 4 skipped** (`E2E_VOICE` scenarios, skipped by design as before).
- `ruff check app tests` and `ruff format --check app tests`: clean.

## Summary
| AC | Result |
|---|---|
| AC-1 inventory | met |
| AC-2 AWS-only branch | met (remaining mentions only in migration/cutover docs and history) |
| AC-3 backend image | met (incl. drain against LiveKit Cloud, read-only root filesystem) |
| AC-4 frontend image | met |
| AC-5 application changes | met |
| AC-6 Helm chart | met (66 chart tests after the kind fixes; kubeconform 184/184; Checkov 0 failed) |
| AC-7 local cluster | **met for everything except the voice call and drain-with-active-call on kind** (host memory; see AC-7) |
| AC-8 Terraform | met (`plan`/`apply` not run: no AWS access by design) |
| AC-9 ownership | met |
| AC-10 GitOps | met |
| AC-11 release tooling | met |
| AC-12 workflows | met statically (actionlint/ShellCheck/pinning); **not executed on GitHub** (repositories not published) |
| AC-13 documentation | met |
| AC-14 no secrets | met |
| AC-15 regression | met |

Cloud readiness is separate from this: nothing was provisioned; docs/verification/aws-final-report.md §15 lists what only a real AWS
run can verify.

## Addendum 2026-12-19: preparing a real run and a teardown
Changes (commit "Prepare a real AWS run and a clean teardown" and the setup guide): release branch variable
`RELEASE_BRANCH` instead of `RELEASE_ENABLED`; one runner label per account (`runner-setup.sh` registered with
`--no-default-labels` while the workflow asked for `self-hosted`: platform jobs would never have been picked up);
`application_repository` required; `allow_destroy` teardown switch in every foundation/platform/data root;
`terraform-deploy` operation `destroy`; `scripts/teardown-workloads.sh`; chart value `ingress.deletionProtection`;
`publish-repos.sh` optional code owner (CODEOWNERS teams do not exist on personal accounts); docs/aws/setup-guide.md.

| Check | Result |
|---|---|
| `terraform fmt -check -recursive` | clean |
| `terraform validate`, 12 modules + 10 roots (providers from the local mirror: the registry was unreachable) | all valid |
| `tflint --recursive` | 0 issues |
| `checkov --framework terraform` | 494 passed, 0 failed |
| `pytest deploy/helm/voiceai/tests` | 67 passed (new: deletion protection can be switched off/on per value) |
| `deploy/scripts/validate-chart.sh` | valid for dev, qa, staging, production; Checkov 732 passed, 0 failed |
| `actionlint` (release.yaml, terraform-deploy.yaml) | clean |
| `shellcheck` (infrastructure/scripts, scripts) | clean |
| `publish-repos.sh /tmp/x example-user @example-user` | CODEOWNERS entries become `@example-user`, Application repoURLs filled |

Not executed: the destroy path itself (it needs real resources), the workflows on GitHub.

## Addendum 2026-12-19 (later): four separate repositories, releases from main
The previous hosting moved to its own branch, so `main` becomes the AWS line and the repository is AWS-only.
`infrastructure/`, `gitops/nonprod` and `gitops/production` were split out with their history (`git subtree split`)
into the repositories `voice-ai-infrastructure`, `voice-ai-gitops-nonprod` and `voice-ai-gitops-prod`; the
application repository is `voice-ai-app`. Locally the four sit side by side in one `Voice-AI` folder. Repository
names, Terraform defaults (`infrastructure_repository`, GitOps repository names), Argo CD repoURLs and every
cross-repository path were renamed; the GitOps `CODEOWNERS` name the repository owner; `publish-repos.sh` is gone.
The release workflow is back to `main` with `RELEASE_ENABLED` (the `RELEASE_BRANCH` workaround existed only while
`main` served the previous hosting). The application CI no longer runs the GitOps tool tests (each GitOps repository's
`validate` runs them); the identical-copy check of `releasectl.py`/`verification.py` is now a documented rule.
Operator documentation without the previous platforms: the cutover runbook was removed, and the migration report
and file list moved here (`aws-final-report.md`, `aws-implementation-summary.md`).

| Check | Result |
|---|---|
| infrastructure: `terraform fmt -check -recursive`; `terraform validate` on 12 modules + 10 roots | clean; all valid |
| infrastructure: `tflint --recursive`, `shellcheck scripts/*.sh`, `actionlint`, `helm lint charts/platform-baseline` | 0 issues; clean; clean; 0 failed |
| GitOps non-prod and production: `pytest scripts/tests`, `scripts/validate.sh`, `shellcheck`, `actionlint` | 12 + 12 passed; valid (kubeconform not installed locally: skipped); clean; clean |
| `cmp` of `releasectl.py` and `verification.py` across the two GitOps repositories | identical |
| application: `ruff check` + `ruff format --check`; `pytest deploy/helm/voiceai/tests`; `tests/unit/test_config.py` | clean; 67 passed; 12 passed (with the real `secrets.txt` at its new place) |
| application: `actionlint .github/workflows/*.yaml`, `shellcheck scripts/*.sh deploy/scripts/*.sh` | clean |
| `git grep -i 'railway\|vercel\|neon'` outside the dated records (`docs/plan`, `docs/verification`, `docs/features`, `NEW-FIXES.md`) | no matches |

Not executed: the full backend suite (needs the Docker Postgres/Redis, which were not running; no application code
changed), the workflows on GitHub.

## Addendum 2026-12-19 (later): `populate_secrets.py`, the application repository's name
Plan and frozen acceptance criteria: [../plan/aws-populate-secrets.md](../plan/aws-populate-secrets.md). The application
repository was transferred to the `Voice-AI-JZ` organisation as `voice-ai-application`; every link and
cross-repository path in the four repositories follows (this record and the plans keep the earlier name).

| AC | Evidence | Result |
|---|---|---|
| AC-1, AC-2 | `test_reads_account_settings_and_only_non_empty_values`, `test_region_from_the_file`, `test_merges_the_filled_keys_into_the_current_value`, `test_first_values_skipped_secrets_and_still_empty_keys` (a secret whose values are all empty gets no AWS call) | pass |
| AC-3 | `test_rejects_unknown_generated_and_foreign_secrets_and_keys_without_values`, `test_rejects_a_missing_table_and_a_bad_account_id` (all errors before any AWS call) | pass |
| AC-4 | `test_wrong_account_stops_before_secrets_manager` | pass |
| AC-5, AC-6 | `test_first_values_skipped_secrets_and_still_empty_keys` (missing container skipped), `test_unchanged_values_write_nothing` | pass |
| AC-7 | every test that runs the script asserts that none of the test values appears in stdout/stderr; error messages of invalid values and invalid TOML checked too; parameter-validation errors are reported by kind only | pass |
| AC-8 | `test_dry_run_and_declined_confirmation_write_nothing`, `test_confirmation_prompt_and_no_terminal` | pass |
| AC-9, AC-10 | `test_multi_line_pem_and_key_file`, `test_key_file_errors`, `test_value_shapes` | pass |
| AC-11 | `test_reference_lists_every_secret_and_key_with_empty_values`, `test_schema_matches_terraform` (parses `external_secrets`, `platform_secrets`, `generated_secrets`), `test_environments_match_the_data_layers` | pass |
| AC-12 | `test_filled_copies_are_git_ignored_and_the_reference_is_not`; `test_warns_about_a_file_other_users_can_read` (POSIX: runs in CI, skipped on Windows); the test PEM is assembled from pieces so secret scanners do not flag the fixture | pass |
| AC-13 | `git grep populate-secrets` in the four repositories outside the dated records | no matches |
| AC-14 | `terraform-checks` step *populate_secrets.py tests* (boto3 pinned, own virtualenv) | added; first run on GitHub after the push |

| Check | Result |
|---|---|
| `python -m unittest discover -s scripts/tests` (Python 3.12, boto3 1.43.123, botocore `Stubber` validating every request against the Secrets Manager and STS models) | 23 tests, 22 passed, 1 skipped (POSIX-only) |
| `ruff check` (E, F, W, B, UP, SIM, I, PL; line length 120) on `scripts/` | clean |
| `populate_secrets.py --help`; with the unfilled reference file | usage shown, exit 0; "account_id must be the 12-digit AWS account id", exit 2 |
| infrastructure: `terraform fmt -check -recursive`, `terraform validate` of the changed modules and roots, `actionlint`, `shellcheck scripts/*.sh` | clean; valid; clean; clean |

Not executed: a run against a real account (none provisioned).

### First workflow runs on GitHub (2026-12-19, organisation `Voice-AI-JZ`, all four repositories public)
| Repository | First run | Fix | Run after the fix |
|---|---|---|---|
| `voice-ai-infrastructure` | `terraform-checks` failed: `init -lockfile=readonly` in reusable modules, which commit no lock file | modules initialise without `-lockfile=readonly`; roots keep it | `terraform-checks` success, incl. *populate_secrets.py tests*: 23 tests OK (the POSIX test runs on Linux) |
| `voice-ai-gitops-nonprod`, `voice-ai-gitops-prod` | `validate` failed: `checkov==3.4.15` (packaging < 24) and `pytest==9.2.0` (packaging ≥ 24) in one `pip install` | checkov in its own virtualenv, only its entry point on the PATH | `validate` success (tool tests, render + kubeconform + checkov, shellcheck) |
| `voice-ai-application` | `ci` / `release`: *Playwright end-to-end* failed: `scripts/wait-stack.sh` not executable | executable bit on `scripts/wait-stack.sh` and `scripts/stop-stack.sh` | `ci` success (all five jobs); `release` success with `images`, `manifest`, `dev` skipped (`RELEASE_ENABLED` not set) |
