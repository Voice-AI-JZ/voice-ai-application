# Ownership: who manages what

Exactly one owner per object. If you need to change something, change it through its owner; anything else is drift
that the owner reverts (Argo CD self-heal) or that the next `terraform apply` overwrites.

| Object | Owner | Changed through | Notes |
|---|---|---|---|
| State bucket, state KMS key, GitHub OIDC provider, Terraform plan/apply roles | Terraform `bootstrap` | administrator, local or `terraform-deploy` | the apply role cannot modify these (explicit deny) |
| VPC, subnets, NAT, VPC endpoints, flow logs | Terraform `foundation` | `terraform-deploy` | |
| EKS cluster, access entries, managed add-ons (VPC CNI, CoreDNS, kube-proxy, Pod Identity Agent, EBS CSI) | Terraform `foundation` | `terraform-deploy` | node groups: Terraform sets min/max; **desired size belongs to Cluster Autoscaler** (ignored by Terraform after creation) |
| ECR repositories, lifecycle and repository policies | Terraform `foundation` | `terraform-deploy` | images inside them: release workflow (non-prod) / promotion workflow (production) |
| Application CI roles (image build, promotion, verifier), admin/runner hosts, budget | Terraform `foundation` | `terraform-deploy` | |
| Helm releases: AWS Load Balancer Controller, External Secrets, metrics-server, Cluster Autoscaler, Argo CD, kube-state-metrics, cluster-metrics Alloy | Terraform `platform` | `terraform-deploy` (VPC runner) | never edited with `helm upgrade` by hand |
| Namespaces dev/qa/staging/production, ResourceQuota, LimitRange, default-deny + DNS NetworkPolicies, viewer RoleBindings, `gp3-encrypted` StorageClass, ClusterSecretStores, platform ExternalSecrets | Terraform `platform` (`charts/platform-baseline`) | `terraform-deploy` | namespaces carry `helm.sh/resource-policy: keep` |
| Controller IAM roles + Pod Identity associations, platform secrets (`voiceai/platform/*`) | Terraform `platform` | `terraform-deploy` | secret **values**: `populate_secrets.py` |
| RDS instance, ElastiCache groups, documents bucket, env KMS key, env secrets (`voiceai/<env>/*`), workload roles + Pod Identity associations, ACM certificate, DNS alias, alarms | Terraform `data-<env>` | `terraform-deploy` | generated secret values written write-only; provider keys: `populate_secrets.py` |
| Database roles and extensions | `scripts/db-bootstrap.sh` | admin host | idempotent; after restores and DB password rotation |
| Database schema | Alembic migrations in the backend image | Argo CD PreSync Job of each release | never by hand |
| AppProjects, locked `default` project, root Application | GitOps repository `bootstrap/*.yaml` | administrator (`bootstrap/apply.sh`) | not synced from Git on purpose |
| Applications `voiceai-<env>` | root Application `voiceai-<nonprod\|production>-root` | GitOps pull request (`bootstrap/applications/`) | self-heal on; never pruned |
| Everything in `environments/<env>/chart` (Deployments, StatefulSet, Services, Ingress, HPA, PDBs, NetworkPolicies, ExternalSecrets, ServiceAccounts, Role/RoleBinding, hooks) | Argo CD | GitOps pull request (dev: release bot) | self-heal on; prune: automatic in non-prod, by an operator in production |
| `spec.replicas` of `voiceai-api` | HorizontalPodAutoscaler | load | the chart omits it while the HPA is enabled; Applications ignore it |
| Kubernetes Secrets `voiceai-<component>`, `gitops-repository`, `argocd-notifications-secret`, `grafana-cloud` | External Secrets Operator | the Secrets Manager value | never `kubectl edit` |
| The ALB, its listeners, rules, target groups and security groups | AWS Load Balancer Controller | the Ingress/Service annotations in the chart | DNS alias: Terraform `data-<env>` (`create_dns_record`) |
| EBS volumes of Alloy | EBS CSI driver via the StatefulSet's claim | the chart (`alloy.storage`) | `Retain` reclaim policy + PVC retention: never deleted by pruning |
| Pods, ReplicaSets, PVCs of StatefulSets, Endpoints | Kubernetes controllers | their owners above | |

## Dynamically managed fields (never set them in Git or Terraform)
- Node group desired capacity (Cluster Autoscaler) — `lifecycle.ignore_changes` in the EKS module.
- API replica count (HPA) — omitted from the Deployment, `ignoreDifferences` in the Application.
- `status`, `metadata.generation`, defaulted fields of CRDs — Argo CD runs server-side diff.
