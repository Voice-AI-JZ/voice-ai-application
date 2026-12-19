# voiceai on AWS — operator guide

Written for a developer with basic Terraform, Helm, Kubernetes, Argo CD and AWS knowledge. Nothing here has been run
against real AWS accounts yet: the configuration is validated locally (docs/verification/aws-migration.md), and the
first provisioning will be its first real test.

## Architecture
```mermaid
flowchart TB
  subgraph GH[GitHub]
    APP[voice-ai-application<br/>code · Dockerfiles · Helm chart · CI/release]
    INFRA[voice-ai-infrastructure<br/>Terraform]
    GN[voice-ai-gitops-nonprod]
    GP[voice-ai-gitops-prod]
  end
  subgraph NP[AWS non-prod account]
    ECRN[(ECR non-prod)]
    subgraph EKSN[EKS voiceai-nonprod]
      ARGON[Argo CD]
      DEV[ns dev] & QA[ns qa] & STG[ns staging]
    end
    DATAN[(per env: RDS · ElastiCache · S3 · Secrets)]
  end
  subgraph PR[AWS production account]
    ECRP[(ECR production)]
    subgraph EKSP[EKS voiceai-production]
      ARGOP[Argo CD] --> PROD[ns production]
    end
    DATAP[(RDS Multi-AZ · ElastiCache + broker · S3 · Secrets)]
  end
  APP -- "build once, push by commit" --> ECRN
  APP -- "release record + dev" --> GN
  GN --> ARGON --> DEV & QA & STG
  GP --> ARGOP
  ECRN -- "copy by digest (approved)" --> ECRP
  INFRA -. Terraform .-> NP & PR
  DEV & QA & STG --> DATAN
  PROD --> DATAP
  EXT[LiveKit Cloud · Deepgram · ElevenLabs · OpenAI · Grafana Cloud]
  DEV & PROD -. HTTPS/WebRTC .-> EXT
```
Workloads per environment (one Helm release `voiceai`): `api` (FastAPI), `frontend` (nginx SPA), `voice` (LiveKit
worker), `ingestion` (Celery), `dispatcher` (outbox), `alloy` (OTLP collector), Jobs `migrations` (PreSync) and `smoke`
(PostSync). Voice media goes browser ↔ LiveKit Cloud ↔ voice worker, never through the ALB.

## Guides
| Topic | Document |
|---|---|
| **Complete setup from empty accounts, end-to-end run, teardown, re-provisioning (exact URLs and settings)** | [setup-guide.md](setup-guide.md) |
| Decisions and trade-offs | [adr.md](adr.md) |
| Who owns which resource | [ownership.md](ownership.md) |
| Accounts, IAM roles, OIDC | [accounts-and-iam.md](accounts-and-iam.md) |
| Terraform: bootstrap, state, order, workflows | [terraform.md](terraform.md) |
| Secrets inventory, population, rotation | [secrets.md](secrets.md) |
| GitHub repositories, environments, apps, plan limits | [github.md](github.md) |
| CI, release, promotion, production authorization | [ci-cd.md](ci-cd.md) |
| Network flows, migrations, voice/Celery shutdown, connection budget, scaling | [operations.md](operations.md) |
| Deployment verification and smoke tests | [verification.md](verification.md) |
| Monitoring, alerting, Alloy | [observability.md](observability.md) |
| Rollback, troubleshooting, disaster recovery | [runbooks.md](runbooks.md) |
| Costs | [cost.md](cost.md) |
| Security and failure-mode review | [security.md](security.md) |
| Future: KEDA, Karpenter, Argo Rollouts, Kargo | [future.md](future.md) |
| How it was built and verified (records) | [plan](../plan/aws-migration.md), [evidence](../verification/aws-migration.md), [report](../verification/aws-final-report.md), [file list](../verification/aws-implementation-summary.md) |

## Repositories
Four repositories, side by side in one local folder (paths in comments and docs such as
`voice-ai-infrastructure/scripts/runner-setup.sh` refer to this layout):
```
Voice-AI/
├── voice-ai-application/          application
│   ├── backend/  frontend/        code and Dockerfiles
│   ├── deploy/helm/voiceai/       canonical Helm chart (+ ci/ values for 4 environments, tests/)
│   ├── deploy/scripts/            validate-chart.sh: lint + render + kubeconform + checkov
│   ├── .github/workflows/         ci.yaml, release.yaml
│   └── docs/aws/                  this operator guide
├── voice-ai-infrastructure/       Terraform (modules/, live/<account>/<layer>), charts/platform-baseline,
│                                  scripts/, workflows terraform-checks and terraform-deploy
├── voice-ai-gitops-nonprod/       releases/, environments/{dev,qa,staging}, verifications/, bootstrap/, scripts/,
│                                  workflows validate, promote, deployment-status
└── voice-ai-gitops-prod/          the same for production, workflow promote-production
```
Each is its own Git repository with its own history, CI and access rules; nothing is shared through the file system.
`releasectl.py` and `verification.py` exist in both GitOps repositories as identical copies: change them together.

## First non-production environment (dev), step by step
Overview only: [setup-guide.md](setup-guide.md) is the complete version (accounts, quotas, DNS, GitHub Apps and
rulesets, exact variables, the first-release smoke/DNS order, production, teardown).

Prerequisites: two AWS accounts, administrator access to the non-prod one (`aws sso login`), Terraform ≥ 1.11, Helm,
kubectl, the AWS CLI, `jq`, a GitHub organisation (or user) where you can create repositories and GitHub Apps,
a DNS zone for `dev.<your domain>` (Route 53 recommended), a LiveKit Cloud project and provider keys for dev, a Grafana
Cloud stack.
1. **Repositories**: create the three repositories on GitHub (visibility: [setup-guide.md](setup-guide.md) 0.3),
   push the local `voice-ai-infrastructure`, `voice-ai-gitops-nonprod` and `voice-ai-gitops-prod`, apply the branch
   protection from [github.md](github.md).
2. **Bootstrap**: in `voice-ai-infrastructure`, fill `live/nonprod/bootstrap/terraform.tfvars`
   (from `.example`), then `scripts/bootstrap-account.sh nonprod <account id>`. Note the role ARNs and the bucket.
3. **GitHub environments** of the infrastructure repository: `nonprod-plan`, `nonprod-apply` with `AWS_ACCOUNT_ID`,
   `AWS_REGION`, `TF_ROLE_ARN`, `TF_STATE_BUCKET`, `TF_VARS`, secret `TF_PLAN_ENCRYPTION_KEY` (`openssl rand -hex 32`).
4. **Foundation**: Actions → *terraform-deploy* (nonprod, foundation) → review the plan → approve apply (~20 min).
   Outputs: cluster name, ECR URLs, CI role ARNs, admin/runner instance ids.
5. **Runner**: `aws ssm start-session --target <ci_runner_instance_id>`; copy `scripts/runner-setup.sh` and run
   `sudo bash runner-setup.sh nonprod <owner>/voice-ai-infrastructure <runner version> <sha256>` (token from the
   repository settings; label `voiceai-vpc-nonprod`).
6. **Platform**: *terraform-deploy* (nonprod, platform) — installs the controllers, Argo CD and the namespaces.
7. **GitHub Apps**: create *voiceai-argocd-nonprod* (contents read, commit statuses write) and *voiceai-gitops-bot*
   (contents write, pull requests write, commit statuses read); install them on `voice-ai-gitops-nonprod`. Store the
   Argo CD App (`argocd-repository` and `argocd-notifications`, same App) and `grafana-cloud` in the platform tables
   of your values file and run `scripts/populate_secrets.py <file> --account nonprod` ([secrets.md](secrets.md)).
8. **Data**: fill `TF_VARS["data-dev"]` (`public_host`, `smoke_account_email`, `route53_zone_id`, `state_bucket`,
   `alarm_emails`), run *terraform-deploy* (nonprod, data-dev). Validate the ACM certificate (automatic with Route 53).
9. **Database roles**: on the admin host: `scripts/db-bootstrap.sh <acct> dev 80`.
10. **Provider secrets**: the `voiceai/dev/*` tables of the values file, then the same `populate_secrets.py` command
    ([secrets.md](secrets.md)).
11. **GitOps values**: `terraform output helm_values` of data-dev → `environments/dev/values.yaml` in
    `voice-ai-gitops-nonprod` (bucket, certificate ARN, CIDRs, host); set `config.livekitUrl`; `smoke.enabled: false`
    until step 14 (the smoke test calls the public URL); PR → merge.
12. **Argo CD**: on the admin host `bootstrap/apply.sh https://github.com/<owner>/voice-ai-gitops-nonprod.git`.
13. **Application repository**: environments `image-build` and `dev` and the variables from [github.md](github.md);
    set the repository variable `RELEASE_ENABLED` to `true`; merge a code change into `main`. The workflow builds,
    pushes, publishes the release to dev and waits for `argocd/voiceai-dev`.
14. **DNS**: once the ALB exists, set `create_dns_record = true` for data-dev and apply again; then remove
    `smoke.enabled: false` (PR) so the next sync runs the smoke test.
15. **LiveKit webhook**: `https://dev.<domain>/webhooks/livekit` with the dev project's API key.
Repeat 8–12 for qa and staging (namespaces already exist), then promote with the *promote* workflow.

## Promote a verified release to production
1. Production account once: steps 2–12 with `production` (data-production; Applications from
   `voice-ai-gitops-prod`), and re-apply non-prod foundation with
   `production_promotion_role_arns = ["arn:aws:iam::<prod>:role/voiceai-production-image-promotion"]`.
2. Make sure the release passed staging: `argocd/voiceai-staging` is green on the GitOps commit that deployed it.
3. `voice-ai-gitops-prod` → Actions → *promote-production* (release id, change reference) → approve the
   `production` environment (if your plan supports reviewers) → the job copies the images by digest and opens a PR.
4. A release manager reviews and merges the PR; *deployment-status* waits for `argocd/voiceai-production`.

## Remove everything again
[setup-guide.md](setup-guide.md) section 11: unprotect the production ALB through GitOps, `teardown-workloads.sh` on
each admin host, then per layer `allow_destroy` → apply → *terraform-deploy* with operation `destroy`: data layers,
platforms, foundations. The bootstrap of each account stays for the next provisioning.
