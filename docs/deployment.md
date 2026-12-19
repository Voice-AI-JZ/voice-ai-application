# Deployment

The application runs on **AWS**: EKS (one shared non-production cluster with `dev`, `qa` and `staging` namespaces,
and a separate production account and cluster), provisioned with Terraform, released with GitHub Actions and
delivered by Argo CD from GitOps repositories.

| What | Where |
|---|---|
| Setup from empty AWS accounts to production, and teardown | [docs/aws/setup-guide.md](aws/setup-guide.md) |
| Operator guide (architecture, IAM, secrets, CI/CD, operations, runbooks) | [docs/aws/README.md](aws/README.md) |
| Architecture decisions | [docs/aws/adr.md](aws/adr.md) |
| Application Helm chart | [deploy/helm/voiceai](../deploy/helm/voiceai) |
| CI and release workflows | [.github/workflows](../.github/workflows) |
| Infrastructure (Terraform) | [voice-ai-infrastructure](https://github.com/Voice-AI-JZ/voice-ai-infrastructure) |
| Desired state per environment | [voice-ai-gitops-nonprod](https://github.com/Voice-AI-JZ/voice-ai-gitops-nonprod) (dev, qa, staging), [voice-ai-gitops-prod](https://github.com/Voice-AI-JZ/voice-ai-gitops-prod) (production) |

The images: `backend/Dockerfile` (one image for the API, the voice worker, the Celery ingestion worker, the outbox
dispatcher, the migration Job and the smoke-test Job) and `frontend/Dockerfile` (the SPA on unprivileged nginx; the
same image for every environment, configured at runtime through `/runtime-config.js`).
