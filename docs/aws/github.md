# GitHub repositories, environments and authorization

## Repositories
| Repository | From this workspace | Visibility | Protection of `main` |
|---|---|---|---|
| application (this one) | repository root | as today (public) | PR + required checks `ci / *`; no force push |
| `voiceai-infrastructure` | `infrastructure/` | private | PR + 1 review + required check `terraform-checks / static`; no bypass |
| `voiceai-gitops-nonprod` | `gitops/nonprod/` | private | PR + required check `validate`; CODEOWNERS review; **bypass for the GitOps bot App only** (dev deployments push to `main`) |
| `voiceai-gitops-production` | `gitops/production/` | private | PR + required check `validate` + CODEOWNERS review (release managers); **no bypass for anyone**, no force push, linear history |

`scripts/publish-repos.sh <target-dir>` creates the three repositories' initial commits from the directories above
(it does not push; add the remotes yourself). Nothing in this workspace was pushed to any of them.

## GitHub Apps (cross-repository automation; GITHUB_TOKEN cannot write to another repository)
| App | Installed on | Permissions | Used by |
|---|---|---|---|
| **voiceai-gitops-bot** | `voiceai-gitops-nonprod` | contents: write, pull requests: write, commit statuses: read | app release workflow (dev), non-prod promote workflow |
| **voiceai-production-bot** | `voiceai-gitops-production`; `voiceai-gitops-nonprod` (read only, see note) | contents: write, pull requests: write, commit statuses: read | production promote workflow (tokens are minted per job with the minimum permission and repository) |
| **voiceai-argocd-nonprod** / **-production** | the matching GitOps repository | contents: read, commit statuses: write | Argo CD repository credentials and Notifications (stored in `voiceai/platform/argocd-*`) |

Note: App permissions are per App, not per installation. The production bot could request a write token for the
non-prod repository; that cannot touch production. Use a separate read-only App if you want to rule it out.

## Environments, variables and secrets
### Application repository
| Environment | Protection | Variables | Secrets |
|---|---|---|---|
| `image-build` | deployment branches: `main` | `AWS_ACCOUNT_ID` (non-prod), `AWS_REGION`, `AWS_IMAGE_BUILD_ROLE_ARN`, `ECR_BACKEND_REPOSITORY`, `ECR_FRONTEND_REPOSITORY` | – |
| `dev` | deployment branches: `main` | `GITOPS_APP_ID`, `GITOPS_NONPROD_REPOSITORY_NAME` | `GITOPS_APP_PRIVATE_KEY` |
Repository variable: `RELEASE_ENABLED=true` (until it is set, the release workflow runs CI only).

### Infrastructure repository
| Environment | Protection | Variables | Secrets |
|---|---|---|---|
| `nonprod-plan` | – (PR plans) | `AWS_ACCOUNT_ID`, `AWS_REGION`, `TF_ROLE_ARN` (plan role), `TF_STATE_BUCKET`, `TF_VARS` (JSON, below) | `TF_PLAN_ENCRYPTION_KEY` |
| `nonprod-apply` | reviewers; branches: `main` | as above with the apply role | `TF_PLAN_ENCRYPTION_KEY` (same value) |
| `production-plan` | reviewers; branches: `main` | production values, plan role | `TF_PLAN_ENCRYPTION_KEY` (production) |
| `production-apply` | reviewers (≠ the person who started the run); branches: `main` | production apply role | same |
`TF_VARS` holds the non-secret inputs per layer, e.g.
`{"foundation": {"aws_account_id": "1111…", "github_owner": "acme", "budget_alert_emails": ["ops@acme.example"]}, "data-dev": {…}}`.

### GitOps repositories
Non-prod: `promote-qa`, `promote-staging` (optional reviewers) with `GITOPS_APP_ID` / `GITOPS_APP_PRIVATE_KEY`.
Production: `production-read` (bot credentials), `production` (**required reviewers**, branch `main`; variables
`AWS_ACCOUNT_ID`, `AWS_REGION`, `AWS_PROMOTION_ROLE_ARN`, `ECR_BACKEND_REPOSITORY`, `ECR_FRONTEND_REPOSITORY`,
`NONPROD_AWS_ACCOUNT_ID`, `PRODUCTION_BOT_APP_ID`; secret `PRODUCTION_BOT_PRIVATE_KEY`); repository variables
`NONPROD_GITOPS_REPOSITORY` and `NONPROD_GITOPS_REPOSITORY_NAME`.

## What your GitHub plan can enforce (verify before relying on it)
- **Environment required reviewers and wait timers** are available for public repositories on every plan, but for
  **private repositories only on GitHub Enterprise** (GitHub documentation, "Deployments and environments").
- Branch protection / rulesets on private repositories need GitHub Pro, Team or Enterprise.
- Organisation-level runner groups (limiting which repositories/workflows use the VPC runner) need an organisation.

If the production GitOps repository is private and the plan is not Enterprise, the `production` environment cannot
require a reviewer. The enforced control is then the **pull request review** on `voiceai-gitops-production`
(branch protection with CODEOWNERS, no bypass) — the promotion workflow only *opens* the pull request, and Argo CD
deploys only what is merged. Copying images into production ECR before that review is harmless (nothing runs them).
Permission to *trigger* `promote-production` (write access) is therefore separate from permission to *authorize*
a deployment (CODEOWNERS approval); give the release-manager team the latter only.

## Self-hosted runner rules
- One runner instance per repository that needs it (infrastructure; optionally GitOps verification), label
  `voiceai-vpc`, registered with `infrastructure/scripts/runner-setup.sh`.
- Only `workflow_dispatch`/`push` workflows may use it; pull-request workflows run on GitHub-hosted runners only
  (`terraform-checks.yaml`). Restrict write access to those repositories: anyone who can push a branch can change a
  workflow file. Production uses its own runner in the production VPC; untrusted code never reaches it.
- Action pinning: every third-party action is pinned to a commit SHA (comment = tag). Update them deliberately.
