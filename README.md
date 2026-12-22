# Guptagu Voice Reception — hybrid AI phone receptionist

A caller "phones" a small business; an AI voice agent answers using the business's knowledge and tools and, when
needed, hands the live call to a human receptionist who speaks the caller's language, together with the conversation
so far. Calls are simulated from the browser (real phone numbers need address verification), but the voice path is
real: browser ⇄ LiveKit ⇄ Python agent (Deepgram → gpt-6-luna → ElevenLabs).

It runs cloud-native on AWS: a non-production account (dev, qa, staging) and a production account, each with a
private EKS cluster provisioned by Terraform. Images are built once and promoted by digest, Argo CD deploys from GitOps
repositories, and GitHub Actions authenticates to AWS with OIDC (no access keys anywhere).

## Repositories
The system is four repositories. Locally they sit side by side in one folder:
```
Voice-AI/
├── voice-ai-application/       this repository: backend, frontend, Dockerfiles, Helm chart, CI and release, docs
├── voice-ai-infrastructure/    Terraform for both AWS accounts, operator scripts, plan/apply workflows
├── voice-ai-gitops-nonprod/    desired state of dev, qa and staging (Argo CD on the non-prod cluster)
└── voice-ai-gitops-prod/       desired state of production (Argo CD on the production cluster)
```

| Repository | Owns | Changed by |
|---|---|---|
| [voice-ai-application](https://github.com/Voice-AI-JZ/voice-ai-application) | application code, the Helm chart, `ci.yaml` and `release.yaml`, the documentation | pull requests with required CI checks |
| [voice-ai-infrastructure](https://github.com/Voice-AI-JZ/voice-ai-infrastructure) | VPCs, EKS, ECR, RDS, ElastiCache, S3, Secrets Manager, IAM and OIDC roles, Argo CD installation | `terraform-deploy`: a reviewed plan, then an approved apply |
| [voice-ai-gitops-nonprod](https://github.com/Voice-AI-JZ/voice-ai-gitops-nonprod) | release records and per-environment values for dev, qa, staging | the release workflow (dev), promotion pull requests (qa, staging) |
| [voice-ai-gitops-prod](https://github.com/Voice-AI-JZ/voice-ai-gitops-prod) | release records and values for production | an approved production promotion, merged as a reviewed pull request |

Production has its own GitOps repository so that no non-production credential (the build workflow, the GitOps bot,
the non-prod Argo CD) can change what runs in production.

## From a pull request to production
```mermaid
flowchart LR
  PR[pull request] --> CI[CI: lint, tests, e2e,<br/>chart checks, Trivy]
  CI --> REL[release on main:<br/>build once, push to<br/>non-prod ECR]
  REL --> DEV[GitOps commit → Argo CD<br/>dev: migrate, roll out,<br/>smoke test]
  DEV --> QA[promote → qa]
  QA --> STG[promote → staging]
  STG --> PRD[promote-production:<br/>approval, copy images by<br/>digest, reviewed PR]
  PRD --> PROD[Argo CD → production]
```
A promotion accepts only a release that is verified in the previous environment: Argo CD marks the GitOps commit
that deployed it once the sync, the PreSync database migration and the PostSync smoke test succeeded.

## Documentation
| Topic | Where |
|---|---|
| Set everything up on AWS, run dev → production, tear it down again | [docs/aws/setup-guide.md](docs/aws/setup-guide.md) |
| AWS architecture, decisions, operations, runbooks | [docs/aws/](docs/aws/README.md) |
| Application architecture, flows, decisions | [docs/architecture.md](docs/architecture.md) |

## What's inside
| Area | Highlights |
|---|---|
| Roles | Guptagu admin (receptionists, languages, assignments) · business owner (profile, numbers, slots, documents) · receptionist (assigned businesses, booking, knowledge search, live calls) |
| Voice | LiveKit Agents worker per call; English greeting (English is the default language), then replies in the caller's language; tools for slots, booking, caller details, knowledge search and handoff |
| Handoff | Language-aware, atomic (Redis Lua) and acknowledged: offer → accept → receptionist verified in the room → AI stops → human live; works across many FastAPI processes |
| Resilience | Every waiting state has a Redis deadline (offer, join, AI stop, rejoin grace); LiveKit webhooks end or re-route calls when a caller, receptionist or the agent drops out; a reaper closes stale calls; the voice job shuts down cleanly on startup failure, supersession or lost supervision |
| Knowledge | Upload → S3 → transactional outbox → Celery → heading-aware chunks → pgvector + full-text → hybrid retrieval (RRF) with cited answers |
| Realtime | WebSockets with one-time tickets, per-process socket registries, Redis presence + pub/sub routing |
| Observability | OpenTelemetry in every Python process: one trace per document (upload → outbox → Celery → ingestion stages) and per call (API ↔ voice worker, STT/LLM/TTS spans), domain metrics (handoff time-to-human, reply latency, outbox/queue lag, tool errors), logs with trace ids; `grafana/otel-lgtm` locally, Grafana Alloy per environment on EKS (EBS-backed queue) → Grafana Cloud; three provisioned dashboards |

## Demo accounts (seeded locally and in dev and qa; never in staging or production)
| Role | Email | Password |
|---|---|---|
| Admin | `admin@guptagu.demo` | `Admin@12345` |
| Business (Müller Haustechnik GmbH, Berlin) | `owner@mueller-haustechnik.demo` | `Business@12345` |
| Business (Riverside Dental Practice, London) | `owner@riverside-dental.demo` | `Business@12345` |
| Business (Northgate Auto Care, Manchester) | `owner@northgate-autocare.demo` | `Business@12345` |
| Receptionist — German, English (Müller) | `anna.schmidt@guptagu.demo` | `Reception@123` |
| Receptionist — English, Hindi (Müller) | `ravi.kumar@guptagu.demo` | `Reception@123` |
| Receptionist — German (Müller) | `lukas.weber@guptagu.demo` | `Reception@123` |
| Receptionist — Spanish, English, Italian (unassigned) | `sofia.garcia@guptagu.demo` | `Reception@123` |
| Receptionist — English (Riverside, Northgate) | `emily.clarke@guptagu.demo` | `Reception@123` |
| Receptionist — English, French (Riverside) | `james.okafor@guptagu.demo` | `Reception@123` |
| Receptionist — English, Hindi (Riverside, Northgate) | `priya.sharma@guptagu.demo` | `Reception@123` |
| Receptionist — English (Northgate) | `oliver.bennett@guptagu.demo` | `Reception@123` |

The two UK businesses come with knowledge documents (price lists, policies, FAQs in
`backend/app/demo_data/documents/`): the API uploads them at startup where `SEED_DEMO_DOCUMENTS` is on (local
devstack, dev and qa), only for a demo business that has no documents yet.

Login forms are prefilled in development (`frontend/.env.development`); production builds never contain these.

## Prerequisites
Docker Desktop, Node 22+, [uv](https://docs.astral.sh/uv/) (installs Python 3.12), and `secrets.txt` in the repo
root (git-ignored) with AWS, LiveKit, Deepgram, ElevenLabs and OpenAI keys — any key can be overridden by an
environment variable.

## Run locally
```bash
docker compose up -d postgres redis                  # Postgres+pgvector :55432, Redis :46379
docker compose up -d observability                   # optional: Grafana :3000 (admin/admin), OTLP :4318
cd backend && uv sync
uv run alembic upgrade head && uv run python -m app.scripts.seed --with-slots
uv run python -m app.scripts.devstack --voice        # 2× FastAPI (:8000, :8001), dispatcher, Celery, voice worker
cd ../frontend && npm install && npm run dev         # http://localhost:5173
```
`devstack --e2e` resets a separate `voiceai_e2e` database and mocks the LLM/embeddings; add `--live` to use the real
models with that fresh database. To see cross-process routing through a load balancer:
`devstack --host 0.0.0.0` + `docker compose --profile lb up -d nginx` (port 58080).

Telemetry: when the `observability` container answers on 4318, `devstack` points every process at it and Grafana
shows the *Voice AI* folder (Calls & handoff · Knowledge ingestion · Service health; `infra/grafana`). Without the
container, telemetry is off. Production wiring (Alloy on EKS → Grafana Cloud): [docs/aws/observability.md](docs/aws/observability.md).

## Tests
```bash
cd backend
uv run pytest                                        # unit + API + integration (incl. two-process tests); LLM/S3 mocked
uv run pytest -m live                                # real gpt-6-luna / embeddings (cents)
uv run pytest -m livekit                             # real LiveKit Cloud round trips
uv run pytest tests/live/test_s3_live.py -m s3live   # real S3 bucket
uv run python -m tests.live.scenarios                # multilingual voice scenarios (needs devstack --e2e --live --voice)

cd ../frontend
npm test                                             # Vitest
npm run e2e                                          # Playwright (needs devstack --e2e [--voice]); E2E_VOICE=1 for live voice
```

## Known limitations / follow-ups
- The S3 IAM user lacks `s3:DeleteObject`; uploads work, but the clean-up path on a failed DB write is best effort.
- Median speech-end → reply latency was ~4 s from India with the previous model (gpt-5-nano, since retired by OpenAI); not
  measured again with gpt-6-luna.
