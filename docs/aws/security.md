# Security review and failure-mode review

Reviewed from four perspectives (platform engineer, application developer, security engineer, incident responder)
after the implementation. Findings were either fixed in the code or are listed under *remaining trade-offs*.

## Controls
| Area | Control |
|---|---|
| Account separation | production in its own account; no non-prod identity can assume a production role; the only cross-account path is production *pulling* from non-prod ECR |
| Terraform | account guard (`allowed_account_ids`) in every root; separate plan/apply roles; apply only from `main` in protected environments; the apply role cannot modify its own trust, the OIDC provider, the state bucket or its key; state encrypted, versioned, TLS-only; saved plans encrypted, checksum-, commit- and age-verified |
| CI identities | GitHub OIDC with exact subjects (repository + environment), audience `sts.amazonaws.com`; no static AWS keys anywhere; minimal `permissions:` per workflow/job; third-party actions pinned to commit SHAs; pull-request workflows hold no AWS credentials (non-prod read-only plans only for same-repository PRs) |
| Production authorization | separate production GitOps repository; promotion opens a PR; CODEOWNERS review on a branch without bypass; GitHub environment reviewers where the plan supports them |
| Kubernetes access | private API endpoint; access entries (no aws-auth); admin via SSM host; namespace-scoped view for verifiers/developers |
| Argo CD | ClusterIP only, no public UI; AppProjects restrict source repository, destination namespace and resource kinds (nothing cluster-scoped); `default` project locked; projects and the root Application applied by an admin, not by Git; the root may create only Applications; production prunes manually; RBAC default none |
| Workloads | Pod Security `restricted` enforced on app namespaces; non-root, read-only root filesystem, no privilege escalation, all capabilities dropped, seccomp RuntimeDefault; no ServiceAccount token except the smoke Job (read-only Role); resource limits; quotas and limit ranges |
| Network | default-deny ingress/egress per namespace; per-workload allow rules (ALB subnets, named peers, DB subnets, Pod Identity agent, HTTPS egress); `/internal/*` not routed by the ALB and token-protected; RDS/ElastiCache in subnets without internet routes, security groups from the node SG only (+ admin host for Postgres); ALB with TLS 1.2/1.3 policy, HTTP→HTTPS redirect, invalid headers dropped, optional source CIDRs and WAF |
| Identity in AWS | Pod Identity roles bound to cluster + namespace + ServiceAccount (session tags); S3 actions limited to `documents/*` of the environment's bucket; a bucket policy denies object access to anyone else (incl. read-only roles); IMDSv2 with hop limit 1 (pods cannot use the node role) |
| Secrets | Secrets Manager with a KMS key per environment; generated values never in Terraform state; one Kubernetes Secret per workload with only its keys; ClusterSecretStores restricted to their namespace and to an environment-scoped IAM role; secret scan in CI |
| Data | RDS encrypted, TLS enforced (`rds.force_ssl`, `verify-full` against the RDS CA), app role without DDL, migrator role separate, master never used by the app; ElastiCache encrypted at rest and in transit with AUTH; S3 encrypted, versioned, public access blocked, TLS-only |
| Supply chain | base images pinned by digest; locked Python (`uv.lock`) and npm (`package-lock.json`) dependencies; Trivy on dependencies, images (fixable CRITICAL blocks the release) and configuration; images immutable and deployed by digest; production images copied by digest with verification |
| Telemetry | PII and credentials removed in the services and again in Alloy; Grafana credentials only in the Alloy pods |
| Application | tenant isolation unchanged (every business-scoped query filters by the caller's business/assignment; no change to authorization code); production start-up guard for secrets and CORS; demo seeding refused in production |

## Failure modes reviewed
| Failure | Effect | Mitigation |
|---|---|---|
| Migration fails | sync stops in PreSync | old pods keep serving; fix forward |
| Migration blocks on a lock | — | `lock_timeout` 10 s fails fast |
| Two migrations at once | — | Postgres advisory lock |
| New pods never get Ready | rollout stalls | `maxUnavailable 0`, progress deadline, Argo CD degraded → `argocd/voiceai-<env>` failure |
| Smoke test fails | sync failed | promotion impossible; rollback via GitOps |
| Voice pod terminated | calls on it continue until drained (≤ 30 min) | drain + grace period; CA cannot evict |
| Celery pod terminated | running task finishes or is redelivered | warm shutdown, late ack, idempotent task |
| Dispatcher crash mid-batch | row republished | at-least-once + idempotent handler |
| Redis/RDS failover | short errors | retries/reconnect, outbox, reaper |
| Grafana Cloud outage | telemetry buffered ≤ 1 h on disk | app unaffected |
| ESO/Secrets Manager outage | existing Secrets stay | pods keep running; new pods start with the cached Secret |
| Argo CD down | no deployments | workloads unaffected |
| GitHub down | no releases/promotions | clusters unaffected |
| NAT/AZ failure (non-prod) | egress lost in other AZs | production: NAT per AZ, endpoints |
| Compromised non-prod CI | non-prod affected | cannot write production ECR or GitOps |
| Compromised GitOps non-prod write access | non-prod affected | AppProjects limit kinds/namespaces, also for Applications added through the root; production unaffected |

## Fixed during the review
- Liveness probes no longer depend on Postgres/Redis (`/api/health/live`) or LiveKit (`/worker`), so dependency
  outages do not restart pods; the dispatcher's liveness uses a heartbeat file.
- `$HOME` must be writable for asyncpg's TLS client-certificate probe with a read-only root filesystem (found in the
  container test) → emptyDir at `/home/appuser`.
- Trivy found a fixable HIGH in `dnspython` and fixable OS vulnerabilities in both base images → upgraded.
- Kubernetes service-link variables can collide with application variables (found with moto in the kind test) → the
  chart's pods use explicit configuration only; consider `enableServiceLinks: false` if a future variable collides.

## Remaining trade-offs (accepted, documented)
- The Terraform apply role is AdministratorAccess (minus its own foundations): infrastructure provisioning needs it;
  protected by environment reviewers and `main`-only.
- The non-prod plan role can read generated non-prod secret values (Terraform refreshes them); production plans never
  run from pull requests.
- Probe ports (8000/8080/8081/12345) accept traffic from the node subnets, which also contain other environments' pods
  (AWS does not document whether kubelet probes are exempt from VPC CNI policies). `/internal/*` stays token-protected.
  Verify on the cluster and remove `probeSourceCidrs` if probes pass without it.
- Egress to the internet is by port (443, LiveKit 7881 and UDP for voice), not by host name.
- The self-hosted runner can be targeted by any workflow in its repository: restrict write access to that repository.
- The upstream Alloy image had 2 HIGH findings with fixes upstream at the time of writing; update the pinned digest when
  Grafana publishes a newer patch.
- ElastiCache and CloudWatch log groups use AWS-managed keys (customer-managed keys add cost without a new boundary).
