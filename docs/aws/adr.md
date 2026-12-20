# Architecture decision record — AWS cloud-native deployment

Status: accepted (2026-12-18; ADR-01 updated 2026-12-19). Each record states the context, the decision, the
alternatives considered and the consequences.

## ADR-01 Three logical repositories, four physical ones
**Context.** Application code, infrastructure and desired state change at different rates and need different
permissions, and non-production automation must never be able to write production desired state. **Decision.** Four separate Git repositories:
`voice-ai-application` (this one), `voice-ai-infrastructure`, and the GitOps repository split into `voice-ai-gitops-nonprod`
and `voice-ai-gitops-prod`. Locally they sit side by side in one folder; none contains another's code.
**Alternatives.** One GitOps repository with CODEOWNERS on `environments/production`: the dev bot needs to push to `main`
(dev is automatic), and a bot that may bypass `main` protection could also change production; path-scoped push rules
exist only on some GitHub plans. A monorepo for application and infrastructure: one set of write permissions for code,
Terraform and deployments. **Consequences.** Two credential domains; the production repository has no bot that may
push to `main`; tooling (`releasectl.py`, `verification.py`) is duplicated in the two GitOps repositories, each tests
its copy, and a change must be made in both.

## ADR-02 Terraform layers and state boundaries
**Decision.** Per account: `bootstrap` (state bucket, OIDC provider, Terraform roles) → `foundation` (VPC, EKS, ECR,
CI roles, hosts, budget) → `platform` (Helm releases, Argo CD, baseline) → `data-<env>`. One state key per layer,
S3-native locking (`use_lockfile`), no Terraform workspaces. **Why.** Cluster creation never depends on reaching the
Kubernetes API; Kubernetes/Helm providers run in a separate root once the cluster is ACTIVE; an environment's data can be
planned and applied without touching the others. **Consequences.** Remote-state reads between layers (`terraform_remote_state`);
a documented apply order.

## ADR-03 Private EKS API, SSM-only hosts, a VPC self-hosted runner
**Decision.** API endpoint private (production: enforced by a validation rule; non-prod: optional CIDR-restricted public
access). An SSM-managed admin host (no SSH, no inbound rules) for operators and a separate runner host for the
`platform` layer and verification jobs. **Alternatives.** Public endpoint with CIDR allow-list (GitHub-hosted runner IPs
are not stable); AWS CodeBuild in the VPC (another CI system). **Consequences.** The runner is a trust anchor:
one per account, registered to the infrastructure repository with the single label `voiceai-vpc-<account>`, never
used by pull-request workflows (docs/aws/github.md).

## ADR-04 Workload identity with EKS Pod Identity
**Decision.** Pod Identity for api/ingestion/dispatcher (documents prefix only), ESO, LBC, Cluster Autoscaler, EBS CSI;
trust policies pin cluster, namespace and ServiceAccount through the session tags. Static AWS keys are removed.
**Alternatives.** IRSA (more moving parts: OIDC provider per cluster, annotations). **Consequences.** boto3 ≥ 1.34.41
required (the image has 1.43); network policies allow egress to the Pod Identity agent (169.254.170.23:80).

## ADR-05 Secrets: Secrets Manager + ESO, generated values never in state
**Decision.** Terraform creates per-environment secret containers (own KMS key) and writes generated values (JWT,
internal token, DB role passwords, Redis AUTH token, smoke password) with ephemeral resources and write-only arguments;
provider keys are written by `scripts/populate_secrets.py`. One `ClusterSecretStore` per environment (Terraform-owned,
usable only from its namespace, assuming an environment-specific read role); the chart creates one `ExternalSecret` per
workload with only its keys. **Alternatives.** Namespaced `SecretStore`s created by the chart (the app could point one
at another environment's role); Terraform-generated values with `random_password` (values in state).
**Consequences.** Rotation = increase a version counter, re-run db-bootstrap for DB roles, restart pods (runbook).

## ADR-06 Data stores
**RDS PostgreSQL 16** (same major as local/CI; pgvector and btree_gist available), master password managed by RDS,
`rds.force_ssl`, `verify-full` TLS with the RDS CA bundle in the image, roles `voiceai_migrator` (DDL) and `voiceai_app`
(DML) via `db-bootstrap.sql`. **ElastiCache Valkey 8.2** (Redis-OSS compatible), cluster mode disabled (pattern
subscriptions, SCAN, multi-key Lua/MULTI), TLS + AUTH token, `noeviction`; production: replica with Multi-AZ failover
and a separate broker replication group. **Consequences.** Separate instances per environment cost more than shared
ones (docs/aws/cost.md) but give real data isolation.

## ADR-07 One backend image, one workload per process
**Decision.** The existing single backend image (identical dependencies for all processes) runs as separate Deployments
(api, voice, ingestion, dispatcher) and Jobs (migrations, smoke). `tini` is PID 1. The frontend is its own
nginx-unprivileged image. Alloy is the pinned upstream image with the configuration in a ConfigMap (no custom
collector image to build). **Consequences.** Independent scaling, probes, grace periods and rollouts.

## ADR-08 Same-origin frontend with runtime configuration
**Decision.** The ALB routes `/api`, `/ws` (exact) and `/webhooks` to FastAPI and everything else to the SPA; the bundle
uses relative URLs; `/runtime-config.js` (ConfigMap) carries non-secret settings. `/internal/*` is not routed. Version
skew: hashed assets are immutable, HTML is `no-cache`, the frontend target group is sticky, and a failed asset load
reloads once. **Alternatives.** A separate API hostname (CORS, cookie and WebSocket origin complexity, per-environment
builds). **Consequences.** One frontend image for all environments; CORS_ORIGINS is the environment's own origin.

## ADR-09 Atomic releases in GitOps: chart snapshot + values + release values
**Decision.** Each release is recorded immutably (`releases/<id>/release.json` + chart snapshot). Deploying copies the
snapshot to `environments/<env>/chart` and writes `release.values.yaml` (digests) in one commit; Argo CD renders exactly
that directory. **Alternatives.** An OCI chart registry with pinned chart versions and a separate image tag file (two
artifacts to keep in step; another registry to operate). **Consequences.** The GitOps repositories grow by one chart
snapshot (~60 KB) per release; `releasectl check` (required CI) rejects hand edits of snapshots and release values.

## ADR-10 App of Apps with a restricted root; AppProjects outside the synced path
**Decision.** Terraform installs Argo CD (ClusterIP only). Each cluster has one root Application that syncs the
Applications in `bootstrap/applications/` of its GitOps repository (automated, self-heal, no pruning). The root, the
AppProjects and the locked `default` project are applied by an administrator (`bootstrap/apply.sh`), not synced.
**Why.** Application definitions follow Git like everything else, but write access to a GitOps repository must not widen
what Argo CD may deploy: the root's project allows only `Application` objects in `argocd`, and those can only use the
restricted projects. **Alternatives.** Applications applied by an administrator (a manual step for every change, drift
stays unnoticed); a root that also syncs the AppProjects (a commit could lift its own limits).
**Consequences.** Pausing or deleting an Application by hand needs the root paused or deleted first (runbooks.md,
`teardown-workloads.sh`). Production prunes only manually; non-prod prunes automatically (`PruneLast`).

## ADR-11 Migrations as PreSync hooks
**Decision.** `python -m app.scripts.release` in a PreSync Job with the migrator role; its ServiceAccount,
ExternalSecret and egress NetworkPolicy are PreSync hooks at wave −10 so the first sync has no dependency cycle; Alembic
holds a Postgres advisory lock and sets `lock_timeout`; demo seeding is refused when `DEPLOYMENT_ENVIRONMENT=production`.
**Consequences.** A failed migration stops the sync before any new pod starts; migrations must follow
expand-and-contract (docs/aws/operations.md); rollbacks never downgrade the schema.

## ADR-12 Verification through Argo CD commit statuses
**Decision.** Argo CD Notifications sets `argocd/voiceai-<env>` on the synced GitOps commit after the sync of exactly that
revision (PreSync + PostSync smoke Job) succeeded and the app is Healthy. Workflows wait for that status and promotions
require it (evidence in the promotion pull request). **Alternatives.** A workflow polling the Argo CD API (needs network
access to a private Argo CD and credentials with read access in CI). **Consequences.** No inbound access to the
clusters from CI; the gate is tied to a revision, so a previous release's "Synced/Healthy" can never pass it.

## ADR-13 Voice worker draining
**Decision.** SIGTERM → LiveKit `drain()` (worker reports full; waits for active jobs up to `VOICE_DRAIN_TIMEOUT_S`),
`terminationGracePeriodSeconds` = drain + margin, rolling update `maxSurge 1 / maxUnavailable 0`, readiness = registered
with LiveKit, liveness independent of LiveKit, Cluster Autoscaler may not evict. Verified against the SDK source and by
a container test against LiveKit Cloud.

## ADR-14 Not now
Argo Rollouts, Kargo, Karpenter, KEDA, a service mesh, multi-architecture images, WAF, Security Groups for Pods and
external-dns are out of scope for now and described as next steps in docs/aws/future.md.
