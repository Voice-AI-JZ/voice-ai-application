# Deployment verification

A GitOps commit is not a deployment, and "Synced/Healthy" may describe the previous release. A release counts as
deployed in an environment only when all of the following hold for **that** revision:

| Check | Where it runs | What it proves |
|---|---|---|
| PreSync migration Job succeeded | Argo CD hook | schema at head for this release, with the migrator role |
| Workloads rolled out (Argo CD health: Deployments available, StatefulSet ready) | Argo CD | new pods are Ready (API: in the ALB target group — readiness gates) |
| PostSync smoke Job (`python -m app.scripts.smoke`) | in the namespace, release image, read-only ServiceAccount | see below; failure fails the sync |
| Commit status `argocd/voiceai-<env>` = success on the GitOps commit | Argo CD Notifications (`on-deployed`: phase Succeeded, Healthy, once per revision) | the sync of exactly this commit succeeded |
| Release workflow / promotion workflow waits for that status | GitHub Actions (`verification.py wait`) | nobody promotes from a failed or unknown state |

## Smoke checks (`app/scripts/smoke.py`, `smoke.checks` per environment)
| Check | Proves | Default in |
|---|---|---|
| rollout | every Deployment/StatefulSet of the release is fully updated and ready, and every running pod's `imageID` ends with the expected digest (old pods still draining are ignored) | all |
| health | `/api/health` through the public URL (ALB, TLS) answers 200 with database/redis/realtime ok and **`release` = this release on every answer** (10 rounds), so no old target behind the ALB is still serving | all |
| frontend | `/` serves the SPA shell, `/runtime-config.js` names this release | all |
| auth | sign-in with the synthetic monitoring account (`SMOKE_ACCOUNT_*`), `/api/auth/me` | all |
| websocket | one-time ticket + `wss://…/ws` → `connection.ready` (realtime gateway, Redis, ALB WebSocket path) | all |
| telemetry | `/api/health` reports telemetry `ok` (OTLP export to the environment's Alloy works) | all |
| documents | upload a synthetic document → outbox → dispatcher → Celery → ingestion → `ready` → knowledge search finds it → delete | dev, qa, staging |
| call | start a simulated call on a seeded line and wait until a voice worker registered for it (`ai_active`): LiveKit dispatch, voice worker registration, voice → API internal calls; then hang up | dev |

The synthetic account (`synthetic-monitor+<env>@…`, a business owner whose business has **no phone number**, so it never
appears in the call simulator) is created or repaired by the migration Job from `voiceai/<env>/smoke`. Production runs
no document and call checks by default (no writes besides the login); enable `documents` there only if you accept a
synthetic document being created and deleted.

### Not covered automatically (and why)
- **Live audio and the human handoff** need a person (or caller bot) speaking and a receptionist answering. Run
  `tests/live/scenarios.py` (multilingual caller bots) against staging before promoting releases that change the voice
  or handoff path; record the result in the promotion pull request.
- **Network policy enforcement on EKS**: verified by schema and tests only; check once per cluster with
  `kubectl -n <env> exec` from a pod that must be blocked (runbook "Network policy check").
- **ALB target health and AWS controllers** are exercised implicitly by the `health` check through the public URL.

## Manual verification (read-only)
```bash
# On the admin host (SSM), or with the verifier role on the VPC runner:
kubectl -n <env> get application -n argocd voiceai-<env> -o jsonpath='{.status.sync.revision} {.status.health.status}{"\n"}'
kubectl -n <env> get deploy,sts -o wide
kubectl -n <env> logs job/voiceai-smoke          # SMOKE_RESULT {...} line
kubectl -n <env> logs job/voiceai-migrations
curl -s https://<host>/api/health | jq .release
```
