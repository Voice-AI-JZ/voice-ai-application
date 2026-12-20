# Terraform: bootstrap, state, layers, workflows

## Layout
`voice-ai-infrastructure/modules/*` are reusable modules; `voice-ai-infrastructure/live/<account>/<layer>` are root modules, each with
`main.tf`, `variables.tf`, `outputs.tf`, `providers.tf`, `versions.tf`, `backend.tf`, `locals.tf`,
`terraform.tfvars.example` and a committed `.terraform.lock.hcl` (linux_amd64, darwin_arm64, windows_amd64 hashes).
Pinned: Terraform `>= 1.11, < 2` (CI uses 1.17.3), AWS provider 6.75.0, Helm provider 3.3.0, random 3.9.1, modules by
exact version.

## Remote state
- One S3 bucket per account (`voiceai-<account>-tfstate-<account id>`): versioning, SSE-KMS with a dedicated key (rotation
  on), public access blocked, bucket-owner-enforced, TLS-only and TLS ≥ 1.2 policies, noncurrent versions kept 90 days
  (at most 20 per object). The Terraform apply role cannot delete it, change its policy, versioning, encryption or
  public-access block, or delete object versions.
- Keys: `<account>/<layer>/terraform.tfstate`. Locking: `use_lockfile = true` (a `<key>.tflock` object, S3 conditional
  writes; no DynamoDB table). Plans and applies of one layer are also serialised by the workflow concurrency group.
- State contains no generated secret values (ephemeral resources, write-only arguments; the RDS master password is
  managed by RDS). It still contains resource attributes (ARNs, endpoints): access is limited to the Terraform roles.

### Bootstrap (once per account)
The bucket cannot hold the state of the Terraform that creates it, so bootstrap starts with local state:
```bash
cd infrastructure
cp live/nonprod/bootstrap/terraform.tfvars.example live/nonprod/bootstrap/terraform.tfvars   # edit
aws sso login --profile nonprod-admin && export AWS_PROFILE=nonprod-admin
scripts/bootstrap-account.sh nonprod <nonprod account id>
```
The script checks the account, applies with local state, writes `live/nonprod/backend.hcl`, migrates the state into
`s3://…/nonprod/bootstrap/terraform.tfstate` (`terraform init -migrate-state`), verifies a no-op plan and deletes the
local state file. Repeat with `production`.

### State recovery
- *Bad apply / corrupted state*: list versions `aws s3api list-object-versions --bucket <b> --prefix <key>`, copy the
  last good version over the current one (`aws s3api copy-object --copy-source "<b>/<key>?versionId=<id>" …`), then
  `terraform plan` to see what the restored state differs from reality.
- *Stale lock* (a runner died): confirm nothing is running (workflow runs, colleagues), then `terraform force-unlock <id>`
  or delete `<key>.tflock`. Never disable locking.
- *Lost bucket* (should be impossible: versioned, protected): recreate with bootstrap, then `terraform import` the
  resources of each layer, starting with foundation.

## Execution order
```mermaid
flowchart LR
  B[bootstrap<br/>local → S3 state] --> F[foundation<br/>VPC · EKS · ECR · CI roles · hosts]
  F --> R[register VPC runner<br/>SSM]
  R --> P[platform<br/>controllers · Argo CD · baseline]
  P --> D1[data-dev] & D2[data-qa] & D3[data-staging]
  D1 --> G[db-bootstrap · populate secrets · GitOps bootstrap]
  PF[production foundation] --> NF[non-prod foundation again<br/>production_promotion_role_arns]
```
Dependencies: `platform` reads `foundation` outputs; `data-<env>` reads `foundation` (VPC, subnets, node security group,
cluster name) and `platform` (External Secrets controller role, which the environment's read role trusts).
`platform` creates the ClusterSecretStore for each environment before the environment's role exists; ESO reports the
store as not ready until `data-<env>` is applied, then recovers on its own.

## Cost profiles
| | non-prod | production |
|---|---|---|
| NAT | one gateway | one per AZ |
| Interface endpoints | none (NAT) | ecr.api, ecr.dkr, sts, secretsmanager, eks-auth, logs |
| Nodes | 2–6 × m6i/m7i.large | 3–9 × m7i/m6i.xlarge |
| RDS | db.t4g.small/medium, single-AZ, 3–7 days PITR | db.m7g.large Multi-AZ, 30 days PITR, deletion protection |
| ElastiCache | 1 × cache.t4g.micro/small | primary + replica (Multi-AZ failover) + separate broker group |
| Argo CD/controllers | 1 replica | 2 replicas, redis-ha |
All sizes are variables; see docs/aws/cost.md.

## Workflows (infrastructure repository)
- `terraform-checks` (PRs and `main`): fmt, init/validate of every module and root, TFLint (AWS ruleset), Checkov,
  ShellCheck, `helm lint` of the baseline chart; plans of the non-prod AWS-only layers for pull requests from this
  repository (read-only role). Production is never planned from a pull request.
- `terraform-deploy` (manual, `main` only): *plan* in `<account>-plan` → encrypted plan artifact with metadata
  (commit, Terraform version, lock file hash, plan checksum, time) → *apply* in `<account>-apply` (reviewers) verifies all
  of them (max. 2 h old) and runs `terraform apply tfplan`; Terraform itself refuses a plan whose state changed
  ("Saved plan is stale"). The `platform` layer runs on the VPC runner of its account (label `voiceai-vpc-<account>`).
- `terraform-deploy` with operation `destroy`: the same reviewed path with `terraform plan -destroy`; refused unless the
  confirmation input repeats `destroy <account>/<layer>` and `TF_VARS` sets `"allow_destroy": true` for the layer
  (data layers also `"create_dns_record": false`).
- Applies never run on application commits.

## Teardown
Deletion protection, retained data and recovery windows are on by default; `allow_destroy` (every foundation,
platform and data root) switches them off for a deliberate teardown. It must be **applied** before the destroy,
because a destroy plan uses the attributes already in the state:

| Layer | `allow_destroy = true` changes |
|---|---|
| foundation | ECR repositories deletable with images; production EKS deletion protection off |
| platform | platform secrets deleted without recovery window; platform KMS key deletion window 7 days |
| data-* (together with `create_dns_record = false`: the record's ALB lookup fails once the ALB is gone) | documents bucket emptied (all versions) on destroy; secrets deleted without recovery window (a re-provisioning can reuse the names); KMS deletion window 7 days; production RDS deletion protection off and **no final snapshot** |

Before the layers: `scripts/teardown-workloads.sh` on each admin host deletes what the cluster created outside
Terraform (ALBs through the Ingresses, the Alloy EBS volumes) and the Argo CD root Application and projects; the production ALB's deletion
protection is switched off first through the GitOps value `ingress.deletionProtection: false`. Order: data layers,
platform, foundation; bootstrap stays. Step by step: docs/aws/setup-guide.md section 11.

## Local validation
```bash
cd infrastructure
terraform fmt -check -recursive
for d in modules/*/ live/*/*/; do terraform -chdir=$d init -backend=false -lockfile=readonly && terraform -chdir=$d validate; done
tflint --init && tflint --recursive
checkov --directory . --framework terraform --config-file .checkov.yaml
```
Changing a provider or module version: update `versions.tf`/`source` version, run
`terraform providers lock -platform=linux_amd64 -platform=darwin_arm64 -platform=windows_amd64` in every affected root,
commit the lock files with the change.
