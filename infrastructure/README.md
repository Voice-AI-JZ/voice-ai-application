# voiceai infrastructure (Terraform)

Independently publishable repository (`voiceai-infrastructure`) for the AWS infrastructure of the voiceai application:
two AWS accounts (non-prod, production), Terraform ≥ 1.11 with S3-native state locking, reusable modules, one state per
layer. Operator documentation: [docs/aws/](../docs/aws/README.md) in the application repository (copy it along when
you publish this directory as its own repository).

```
bootstrap ─► foundation ─► platform ─► data-<env> ─► (GitOps bootstrap, Argo CD syncs the application)
 state bucket   VPC, EKS,     Helm: LBC, ESO,  RDS, ElastiCache, S3,
 OIDC provider  ECR, CI roles metrics-server,  secrets, workload roles,
 TF roles       admin/runner  CA, Argo CD,     Pod Identity, ACM, alarms
                hosts, budget baseline chart
```

| Path | What |
|---|---|
| `modules/` | Reusable modules: `bootstrap`, `network`, `eks-cluster`, `ecr`, `github-oidc-roles`, `admin-host`, `budget`, `rds-postgres`, `elasticache`, `s3-documents`, `app-environment`, `eks-platform` |
| `live/nonprod/{bootstrap,foundation,platform,data-dev,data-qa,data-staging}` | Non-production account: one shared EKS cluster, one data layer per environment |
| `live/production/{bootstrap,foundation,platform,data-production}` | Production account |
| `charts/platform-baseline/` | Terraform-owned cluster baseline (namespaces, quotas, default-deny policies, ClusterSecretStores, StorageClass) |
| `scripts/` | `bootstrap-account.sh`, `check-account.sh`, `populate-secrets.sh`, `db-bootstrap.sh`/`.sql`, `runner-setup.sh`, `teardown-workloads.sh` |
| `.github/workflows/` | `terraform-checks.yaml` (PRs), `terraform-deploy.yaml` (plan → approved apply, or destroy, of one layer) |

## Execution order (first time, per account)
1. `scripts/bootstrap-account.sh <nonprod|production> <account-id>` (administrator credentials; local state, then
   migrated into the bucket it creates). Put the outputs into the GitHub environments (`docs/aws/github.md`).
2. `foundation` (GitHub-hosted runner, `terraform-deploy` workflow or locally with the apply role).
3. Register the self-hosted runner on the runner instance (`scripts/runner-setup.sh <account> …`, via SSM; label
   `voiceai-vpc-<account>`).
4. `platform` (self-hosted runner: needs the private EKS endpoint).
5. `scripts/populate-secrets.sh … platform argocd-repository|argocd-notifications|grafana-cloud`.
6. `data-<env>` for each environment, then `scripts/db-bootstrap.sh` on the admin host and
   `scripts/populate-secrets.sh … <env> livekit|providers|grafana-cloud`.
7. Production only: re-apply the non-prod `foundation` with `production_promotion_role_arns` (cross-account pull).

Teardown (reverse order): `scripts/teardown-workloads.sh` on each admin host (ALBs, volumes, Argo CD project), then per
layer `"allow_destroy": true` in `TF_VARS` → apply → `terraform-deploy` with operation `destroy`: data layers,
platform, foundation. Bootstrap stays. Step by step: `docs-aws/setup-guide.md` section 12.

Every root refuses to run against another account (`allowed_account_ids`), locks its state with an S3 lock object
(`use_lockfile = true`) and pins Terraform, provider and module versions (lock files hold linux_amd64, darwin_arm64
and windows_amd64 hashes).

## Validate
```bash
terraform fmt -check -recursive
for d in modules/*/ live/*/*/; do terraform -chdir=$d init -backend=false && terraform -chdir=$d validate; done
tflint --init && tflint --recursive
checkov --directory . --framework terraform --config-file .checkov.yaml
shellcheck scripts/*.sh
```
