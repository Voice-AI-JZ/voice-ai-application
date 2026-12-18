# voiceai GitOps — non-production (dev, qa, staging)

Independently publishable repository (`voiceai-gitops-nonprod`). Argo CD on the non-prod EKS cluster syncs
`environments/<env>/chart` of `main` into the namespace of the same name. Production has its own repository
(`voiceai-gitops-production`) and its own credentials: nothing here can change production.

```
releases/<release-id>/release.json   immutable manifest: commit, image digests, chart identity, build run
releases/<release-id>/chart/         validated chart snapshot of that commit
environments/<env>/values.yaml       human-owned configuration (hostnames, ARNs, CIDRs, sizes, checks)
environments/<env>/chart/            = releases/<deployed release>/chart   (written by releasectl)
environments/<env>/release.values.yaml  release id + digests             (written by releasectl)
environments/<env>/HISTORY.md        deployment history (git log is the authoritative record)
verifications/<env>/<release>.json   evidence that a release synced and passed its smoke test in <env>
bootstrap/                           AppProject, locked default project, Applications (applied by an admin)
scripts/releasectl.py, verification.py, validate.sh
```

## Release flow
| Step | Who | How |
|---|---|---|
| dev | application repository release workflow (GitOps bot App) | `releasectl publish --deploy-to dev`, pushed to `main`; waits for `argocd/voiceai-dev` |
| qa | anyone with workflow rights, reviewed PR | Actions → *promote* (release id, target `qa`): evidence from dev, PR |
| staging | as qa | target `staging`, evidence from qa |
| production | production repository | *promote-production* there, evidence from staging (this repository's commit statuses) |
| rollback | as promotion with *rollback* ticked | only to a release verified in that environment before |

A release is **verified** in an environment when the GitOps commit that deployed it carries a successful
`argocd/voiceai-<env>` commit status. Argo CD Notifications sets it after the sync of exactly that revision (PreSync
migrations, PostSync smoke test) succeeded and the application is Healthy.

## Setup (once)
1. Publish this directory as a private repository; protect `main` (pull requests, required check *validate*,
   CODEOWNERS review; allow the GitOps bot App to push to `main` for dev deployments only — see docs/aws/github.md).
2. Replace `OWNER` in `CODEOWNERS`; fill `environments/*/values.yaml` from the Terraform outputs.
3. On the non-prod admin host: `bootstrap/apply.sh https://github.com/<owner>/voiceai-gitops-nonprod.git`.
4. GitHub environments `promote-qa`, `promote-staging`: variable `GITOPS_APP_ID`, secret `GITOPS_APP_PRIVATE_KEY`.

## Validate locally
`bash scripts/validate.sh` and `python3 -m pytest scripts/tests` (needs helm; kubeconform/checkov optional).
