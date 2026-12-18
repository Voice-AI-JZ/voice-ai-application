# Deployment

This branch deploys to **AWS** only: EKS (one shared non-production cluster with `dev`, `qa`, `staging` namespaces and
a separate production account and cluster), provisioned with Terraform, released with GitHub Actions and delivered by
Argo CD from GitOps repositories.

| What | Where |
|---|---|
| Operator guide (start here) | [docs/aws/README.md](aws/README.md) |
| Architecture decisions and acceptance criteria | [docs/plan/aws-migration.md](plan/aws-migration.md), [docs/aws/adr.md](aws/adr.md) |
| Application Helm chart | [deploy/helm/voiceai](../deploy/helm/voiceai) |
| Infrastructure (Terraform) | [infrastructure/](../infrastructure) |
| GitOps repositories (desired state per environment) | [gitops/nonprod](../gitops/nonprod), [gitops/production](../gitops/production) |
| CI and release workflows | [.github/workflows](../.github/workflows) |

The images: `backend/Dockerfile` (one image for the API, the voice worker, the Celery ingestion worker, the outbox
dispatcher, the migration Job and the smoke-test Job) and `frontend/Dockerfile` (the SPA on unprivileged nginx; the
same image for every environment, configured at runtime through `/runtime-config.js`).

The previous Railway (backend) and Vercel (frontend) deployment lives on `main` and keeps serving production until the
cutover described in [docs/aws/cutover.md](aws/cutover.md) is approved and executed.
