# AWS accounts, IAM roles and permissions

## Accounts
| Account | Contains | Nothing from the other account can … |
|---|---|---|
| **non-prod** | VPC, one EKS cluster (`voiceai-nonprod`) with namespaces dev, qa, staging; non-prod ECR (`voiceai/backend`, `voiceai/frontend`); per environment: RDS, ElastiCache, S3, secrets, roles; state bucket `voiceai-nonprod-tfstate-<id>` | … write here except the production promotion role, which may *pull* images |
| **production** | its own VPC, EKS cluster (`voiceai-production`), ECR, RDS (Multi-AZ), ElastiCache (+ broker group), S3, secrets, Argo CD, state bucket | … be written by any non-prod identity: no trust relationship exists in that direction |

Prerequisites per account: an administrator with console/CLI access for the one-time bootstrap (IAM Identity Center
recommended), a service quota check for EKS, EC2 (vCPUs of the node types), Elastic IPs (one per NAT gateway), and RDS.
Region: `ap-southeast-2` by default (variable `aws_region` everywhere).

## Roles
| Role | Account | Assumed by (exact OIDC subject / principal) | Can |
|---|---|---|---|
| `voiceai-<acct>-terraform-plan` | both | infra repo, environment `<acct>-plan`; non-prod also `pull_request` | ReadOnlyAccess; state read + lock file write; secret values of `voiceai/*` (refresh of generated secrets); **denied** object data outside the state bucket; EKS cluster-wide view (platform plans) |
| `voiceai-<acct>-terraform-apply` | both | infra repo, environment `<acct>-apply` | AdministratorAccess minus: changing the Terraform roles, the OIDC provider, the state bucket and its key |
| `voiceai-nonprod-image-build` | non-prod | app repo, environment `image-build` | ECR login; push/pull `voiceai/backend`, `voiceai/frontend` only |
| `voiceai-nonprod-deploy-verifier` | non-prod | GitOps non-prod repo, environments `verify-dev/qa/staging` | `eks:DescribeCluster`; EKS view in dev/qa/staging (optional active checks from the VPC runner) |
| `voiceai-production-image-promotion` | production | GitOps production repo, environment `production` | ECR login; **pull** non-prod `voiceai/*` (also needs the non-prod repository policy), **push** production `voiceai/*` |
| `voiceai-production-deploy-verifier` | production | GitOps production repo, environment `verify-production` | `eks:DescribeCluster`; EKS view in production |
| `voiceai-<env>-api` / `-ingestion` / `-dispatcher` | each | EKS Pod Identity: cluster, namespace `<env>`, ServiceAccount `voiceai-<name>` (session-tag conditions) | `s3:PutObject/GetObject/DeleteObject` (api), `GetObject` (ingestion), `DeleteObject` (dispatcher) on `documents/*` of that environment's bucket |
| `voiceai-<env>-external-secrets` | each | the ESO controller role | read `voiceai/<env>/*`, decrypt with that environment's key |
| `voiceai-<acct>-external-secrets-controller` | both | Pod Identity: `external-secrets/external-secrets` | assume only the environment read roles and the platform read role |
| `voiceai-<acct>-platform-secrets` | both | the ESO controller role | read `voiceai/platform/*` |
| `voiceai-<acct>-aws-load-balancer-controller` | both | Pod Identity: `kube-system/aws-load-balancer-controller` | the controller's official policy for v3.8.0 |
| `voiceai-<acct>-cluster-autoscaler` | both | Pod Identity: `kube-system/cluster-autoscaler` | describe; scale only ASGs tagged for this cluster |
| `voiceai-<acct>-ebs-csi` | both | Pod Identity: `kube-system/ebs-csi-controller-sa` | AmazonEBSCSIDriverPolicy |
| `voiceai-<acct>-admin` (instance) | both | the admin EC2 host | SSM; read DB bootstrap secrets; EKS cluster-admin (access entry) |
| `voiceai-<acct>-runner` (instance) | both | the runner EC2 host | SSM only — jobs assume their own OIDC roles |

GitHub OIDC trust policies use exact `sub` values (`repo:<owner>@<owner-id>/<repo>@<repo-id>:environment:<name>`; the ids
keep a renamed or re-created repository from inheriting the trust), the audience
`sts.amazonaws.com` and the issuer; the module refuses wildcards. Credentials are temporary (1–2 h sessions). No
long-lived AWS key exists anywhere: not in GitHub, Kubernetes, images or Terraform.

## Cross-account image promotion
1. Production `foundation` creates `voiceai-production-image-promotion` with pull rights on the non-prod repository ARNs
   (`nonprod_ecr_repository_arns`).
2. Non-prod `foundation` is re-applied with `production_promotion_role_arns = [<that role>]`: the non-prod repositories
   get a policy allowing exactly that role to pull.
3. The promotion job logs in to both registries and copies by digest (`crane copy src@sha256:… dst:<commit>`), then
   checks the destination digest.

## EKS access
Authentication mode `API` (access entries; no `aws-auth` ConfigMap). Cluster-admin: the Terraform apply role, the admin
host and the break-glass roles you list (`break_glass_admin_role_arns`, e.g. an IAM Identity Center administrator
role). Cluster-wide view incl. Secrets: the Terraform plan role. Namespace view: verifier roles and `viewer_role_arns`.
