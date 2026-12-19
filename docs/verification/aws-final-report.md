# Final implementation report — AWS cloud-native deployment

> **Record of 2026-12-18/19.** Written while the AWS deployment was built inside the application repository. Since
> 2026-12-19, `infrastructure/`, `gitops/nonprod` and `gitops/production` are the separate repositories
> `voice-ai-infrastructure`, `voice-ai-gitops-nonprod` and `voice-ai-gitops-prod`, releases publish from `main`
> (`RELEASE_ENABLED`), and the cutover runbook was removed. Current state: [README](../../README.md),
> [docs/aws](../aws/README.md).

Repository-level completion and cloud readiness are reported separately: **nothing was provisioned in AWS**. Every
statement about AWS behaviour below is either validated locally (stated as such) or marked unverified.

## 1. Existing architecture (audited at `16dd6d1`)
Four Python processes from one image (FastAPI api, LiveKit voice worker, Celery ingestion worker, outbox dispatcher)
plus a release step (Alembic), a React/Vite SPA, and a Grafana Alloy collector; Postgres + pgvector (Neon), Redis
(Railway), S3 via a static IAM user, LiveKit Cloud, Deepgram, ElevenLabs, OpenAI, Grafana Cloud. Deployed on Railway
and Vercel from dashboards; no CI workflows, Helm, Terraform or Kubernetes configuration existed. Details:
docs/plan/aws-migration.md §1.

## 2. Final architecture
Two AWS accounts; per account a Terraform-managed VPC, private EKS 1.37 cluster with managed node groups, ECR,
Argo CD and platform controllers; per environment RDS PostgreSQL 16, ElastiCache Valkey, S3, Secrets Manager, Pod
Identity roles; one Helm chart with a workload per process; GitOps repositories (non-prod, production) holding release
snapshots; GitHub Actions for CI, build-once release, promotion and Terraform. See docs/aws/README.md.

## 3. Decisions
docs/aws/adr.md (14 records). Deviations from the specification: the GitOps repository is two repositories
(credential isolation; explicitly allowed by the specification); generated secrets are written by Terraform with
write-only arguments rather than only by scripts (keeps them out of state while automating them); the ElastiCache
module is written with provider resources (the community module lacks write-only AUTH tokens).

## 4. Files
docs/verification/aws-implementation-summary.md.

## 5. Application behaviour changes
Release id in `/api/health` and telemetry; `/api/health/live`; configurable voice drain, DB pool sizes; TLS for the
Celery broker; migration advisory lock and lock timeout; production refuses demo seeding; synthetic monitoring account;
smoke-test module; same-origin frontend with runtime configuration; WebSocket reconnect jitter and state resync;
removal of Railway/Vercel/Neon tooling. No business logic, authorization or tenant isolation changed.

## 6. Terraform resources and state ownership
docs/aws/ownership.md and docs/aws/terraform.md (state keys `<account>/<layer>/terraform.tfstate`, S3-native locking).

## 7. Helm chart
deploy/helm/voiceai/README.md (components, probes, shutdown, hooks, values).

## 8. Argo CD synchronisation flow
GitOps commit on `main` → Argo CD renders `environments/<env>/chart` with `values.yaml` + `release.values.yaml` →
PreSync (ServiceAccount + ExternalSecret at wave −10, migration Job) → Sync (workloads; HPA owns API replicas) →
PostSync smoke Job → Healthy → Notifications set `argocd/voiceai-<env>` = success on that commit. Self-heal on;
pruning automatic in non-prod, manual in production. Projects and Applications are applied by an administrator.

## 9. Workflows
Application: `ci` (PRs/main/reused), `release` (build once → dev). Infrastructure: `terraform-checks`,
`terraform-deploy`. GitOps non-prod: `validate`, `promote`, `deployment-status`. GitOps production: `validate`,
`promote-production`, `deployment-status`. docs/aws/ci-cd.md.

## 10. Security controls
docs/aws/security.md.

## 11. Database migrations
PreSync Job with the migrator role, advisory lock, lock timeout, expand-and-contract, no automatic downgrade;
docs/aws/operations.md.

## 12. Voice worker and Celery shutdown
docs/aws/operations.md ("Voice worker shutdown", "Celery and dispatcher").

## 13. Tests executed and results
docs/verification/aws-migration.md has every command and its actual output; summary in §14 of this report.

## 14. Summary of results
See the end of docs/verification/aws-migration.md ("Summary").

## 15. Unverified assumptions (need a real AWS run)
- Terraform plans/applies against real accounts (no credentials were used); module/provider behaviour beyond `validate`.
- EKS Pod Identity with the session-tag trust conditions (documented by AWS; not exercised).
- VPC CNI network-policy enforcement and kubelet probe traffic (AWS does not document probe exemption; probe CIDRs are
  allowed explicitly).
- AWS Load Balancer Controller: ALB creation, readiness gates, stickiness and the WebSocket path through the ALB.
- External Secrets with the AWS provider and `role` assumption from Pod Identity credentials.
- RDS specifics of db-bootstrap (rds_superuser instead of superuser) and the RDS CA chain with `verify-full`.
- ElastiCache Valkey 8.2 with `rediss://` from Celery/redis-py (unit-tested configuration only).
- Argo CD Notifications GitHub commit statuses from a GitHub App.
- Cross-account `crane copy` (policy + IAM) and GitHub OIDC trust with environment subjects.
- Cluster Autoscaler behaviour with `safe-to-evict: false` pods; EBS CSI with Pod Identity.

## 16. Manual setup required
docs/aws/README.md steps 1–15 (repositories, bootstrap, GitHub environments/apps, runner registration, secrets,
DNS, LiveKit webhooks, GitOps values from Terraform outputs).

## 17. AWS credentials and permissions needed
An administrator per account for the bootstrap; afterwards only OIDC roles (docs/aws/accounts-and-iam.md).

## 18. GitHub settings
docs/aws/github.md (branch protection, environments, variables, secrets, Apps, plan limitations).

## 19. Known limitations and operational risks
- Single Alloy replica per environment; voice autoscaling not automated; probe ports reachable from node subnets.
- Non-prod plan role can read generated non-prod secrets; Terraform apply role is broad.
- Environment reviewers on private repositories need GitHub Enterprise; otherwise the PR review is the control.
- Resource sizes are estimates, not load-tested.
- The kind test ran without the voice worker (host memory); voice draining was verified with a container against
  LiveKit Cloud instead.

## 20. First non-prod environment
docs/aws/README.md "First non-production environment".

## 21. Promote to production
docs/aws/README.md "Promote a verified release to production" and docs/aws/ci-cd.md.

## 22. Before a real production cutover
Provision and verify dev/qa/staging end to end on AWS (including a live call and a handoff via the live scenarios),
rehearse the database migration in staging, run a staging failover (RDS reboot with failover, ElastiCache failover),
load-test (docs/aws/operations.md), configure alerts and on-call, then follow docs/aws/cutover.md.
