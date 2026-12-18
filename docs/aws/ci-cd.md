# CI, image publication, promotion and production authorization

```mermaid
sequenceDiagram
  autonumber
  participant Dev as Developer
  participant App as App repo (GitHub Actions)
  participant ECRn as non-prod ECR
  participant GN as GitOps non-prod
  participant ArgoN as Argo CD non-prod
  participant GP as GitOps production
  participant ECRp as production ECR
  participant ArgoP as Argo CD production
  Dev->>App: merge PR to main (ci green)
  App->>App: ci on the merged commit (workflow_call)
  App->>ECRn: build once, Trivy gate, push :<commit sha> (immutable)
  App->>GN: release r<N>-<sha7>: manifest + chart snapshot, environments/dev → push main (bot)
  ArgoN->>ArgoN: sync dev: PreSync migrations → rollout → PostSync smoke
  ArgoN-->>GN: commit status argocd/voiceai-dev = success
  App->>GN: wait for that status (release workflow)
  Dev->>GN: Actions › promote (release, qa) → PR with dev evidence → review → merge
  ArgoN-->>GN: argocd/voiceai-qa = success
  Dev->>GN: promote (release, staging) → PR → merge → argocd/voiceai-staging = success
  Dev->>GP: Actions › promote-production (release)
  GP->>GN: prove argocd/voiceai-staging success for that release
  GP->>ECRp: (environment "production" approved) crane copy by digest, verify digests
  GP->>GP: PR: release record + environments/production
  Dev->>GP: CODEOWNERS approval, merge
  ArgoP->>ArgoP: sync production (migrations, rollout, smoke)
  ArgoP-->>GP: argocd/voiceai-production = success
```

## CI (`.github/workflows/ci.yaml`)
| Job | Checks |
|---|---|
| backend | `uv sync --frozen`; `ruff check`, `ruff format --check` (app, tests); pytest (unit, API, integration incl. two-process WebSocket/handoff tests, migration lock tests) against docker-compose Postgres 16 + pgvector and Redis; LLM, embeddings and S3 mocked; LiveKit server API mocked (dummy credentials) |
| frontend | `npm ci`; `tsc --noEmit`; Vitest; production build |
| e2e | Playwright (Chromium, fake microphone) against `devstack --e2e` with a LiveKit dev server, a moto S3 server and mocked LLMs |
| deploy-config | `deploy/scripts/validate-chart.sh` (helm lint/template for 4 environments, kubeconform strict + CRDs, Checkov), chart invariant tests, GitOps tool tests, identical tool copies, actionlint, ShellCheck |
| security | both images built; Trivy: repository (dependencies, secrets, misconfiguration; HIGH/CRITICAL fixable fail) and images (fixable CRITICAL fail) |
Not in CI on purpose (cost, external accounts): `pytest -m live`, `-m livekit`, `-m s3live`, `tests/live/scenarios.py`
— run them by hand against staging before a production promotion with significant voice changes. Type checking with
mypy is not configured in this project (ruff only); frontend ESLint is not configured (TypeScript strict mode is).

## Release (`.github/workflows/release.yaml`)
On every push to `main` (code changes) and by hand: `ci` on that exact commit → **images** (environment `image-build`,
OIDC → `voiceai-nonprod-image-build`): per image, if the tag `<commit sha>` exists the run verifies that image's
`org.opencontainers.image.revision` label is this commit and reuses its digest (safe re-runs; tags are immutable);
otherwise build → Trivy (fixable CRITICAL fails) → push → digest → **manifest** (`release.json`, artifact kept 90 days)
→ **dev** (GitOps bot): `releasectl publish --deploy-to dev`, push with rebase retries, wait for `argocd/voiceai-dev`.
The release id `r<run number>-<sha7>` is monotonic; the workflow's concurrency group keeps releases in order.
`latest` tags are never used anywhere; Kubernetes pulls by digest.

Release manifest fields: `release`, `sequence`, `git_sha`, `chart.{name, version, source_revision, source_path, tree_sha256}`,
`images.{backend,frontend}.{repository, tag, digest}`, `images.alloy.{repository, tag, digest}`,
`build.{workflow_run_id, workflow_run_url, created_at, ci, image_scan}` (production adds `imported_from` and
`source_repository` per image).

## Promotion
- **qa / staging** (GitOps non-prod → Actions → *promote*): input = an explicit release id. The workflow records
  verification evidence of the previous environment (`verification.py record`: the commit that deployed that release
  must carry a successful `argocd/voiceai-<previous>` status), `releasectl deploy --require-verified <previous>` (refuses
  an older release than the one running), opens a pull request. Merge = deployment.
- **production** (GitOps production → *promote-production*): see docs/aws/github.md and the production repository's
  README. Images are copied by digest, never rebuilt; a digest mismatch fails the run.
- Two promotions of the same environment cannot interleave (workflow concurrency per target; pull requests conflict on
  the same files). A stale run that tries to install an older release than the one running is refused by the
  monotonic check, unless it is an explicit rollback.
- History: `git log environments/<env>`, `environments/<env>/HISTORY.md`, `verifications/`, the release artifacts.

## Production authorization
Triggering `promote-production` needs write access to the production GitOps repository; the deployment happens only
when a CODEOWNERS member approves and merges the pull request (branch protection without bypass). Where the GitHub
plan supports it, the `production` environment additionally requires a reviewer before the image copy runs.

## Rollback
GitOps only (never `helm rollback`, never `kubectl set image`): Actions → *promote* / *promote-production* with the
previous release id and *rollback* ticked → pull request → merge. See docs/aws/runbooks.md for the checks before rolling
back (migrations, queued tasks, active calls).
