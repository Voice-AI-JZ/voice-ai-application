# voiceai GitOps — production

Independently publishable repository (`voiceai-gitops-production`), separate from the non-prod GitOps repository so
that no non-production credential (build workflow, GitOps bot, non-prod Argo CD) can write production desired state.
Argo CD on the production EKS cluster syncs `environments/production/chart` of `main` (automated sync and self-heal;
pruning only by an operator).

Layout and tooling are the same as the non-prod repository (`releases/`, `environments/production/`,
`verifications/`, `bootstrap/`, `scripts/releasectl.py`, `scripts/verification.py`, `scripts/validate.sh`).

## Promotion to production
Actions → **promote-production** with the release id (and a change reference):
1. *prepare* (no AWS access): proves the release is verified in staging — a successful `argocd/voiceai-staging`
   status on the non-prod GitOps commit that deployed it — and takes the non-prod release record along.
2. *promote* (GitHub environment `production`: required reviewers, `main` only): assumes the production
   image-promotion role (OIDC), copies the backend and frontend images **by digest** from non-prod ECR into production
   ECR with crane, fails on any digest mismatch, imports the release with production repositories, and opens a pull
   request.
3. A CODEOWNERS review merges the pull request; Argo CD deploys it; *deployment-status* waits for
   `argocd/voiceai-production` on the merge commit.

Rollback: the same workflow with *rollback*: only to a release that was verified in production before.

## Setup (once)
1. Publish as a private repository; protect `main`: pull requests only, 1+ CODEOWNERS approval, required check
   *validate*, no bypass for anyone (bots included), no force pushes.
2. Environment `production`: required reviewers (GitHub Enterprise for private repositories; otherwise see
   docs/aws/github.md), deployment branch `main`; variables `AWS_ACCOUNT_ID`, `AWS_REGION`, `AWS_PROMOTION_ROLE_ARN`,
   `ECR_BACKEND_REPOSITORY`, `ECR_FRONTEND_REPOSITORY`, `NONPROD_AWS_ACCOUNT_ID`, `PRODUCTION_BOT_APP_ID`;
   secret `PRODUCTION_BOT_PRIVATE_KEY`. Environment `production-read`: `PRODUCTION_BOT_APP_ID`,
   `PRODUCTION_BOT_PRIVATE_KEY`. Repository variables `NONPROD_GITOPS_REPOSITORY` (owner/name) and
   `NONPROD_GITOPS_REPOSITORY_NAME`.
3. On the production admin host: `bootstrap/apply.sh https://github.com/<owner>/voiceai-gitops-production.git`.
