# eGroup Voice Reception — hybrid AI phone receptionist

A caller "phones" a small business; an AI voice agent answers using the business's knowledge and tools and, when
needed, hands the live call to a human receptionist who speaks the caller's language, together with the conversation
so far. Calls are simulated from the browser (real German numbers need address verification), but the voice path is
real: browser ⇄ LiveKit ⇄ Python agent (Deepgram → gpt-5-nano → ElevenLabs).

- Architecture, flows, decisions: [docs/plan/00-overview.md](docs/plan/00-overview.md)
- Feature specs + frozen acceptance criteria: [docs/features/](docs/features/)
- Verification evidence per feature: [docs/verification/](docs/verification/) (live multilingual run: [F13-run.md](docs/verification/F13-run.md))
- Deployment (AWS: EKS · Terraform · Argo CD · GitHub Actions): [docs/deployment.md](docs/deployment.md) → [docs/aws/](docs/aws/README.md)

## What's inside
| Area | Highlights |
|---|---|
| Roles | eGroup admin (receptionists, languages, assignments) · business owner (profile, numbers, slots, documents) · receptionist (assigned businesses, booking, knowledge search, live calls) |
| Voice | LiveKit Agents worker per call; German greeting with English offer; replies in the caller's language; tools for slots, booking, caller details, knowledge search and handoff |
| Handoff | Language-aware, atomic (Redis Lua) and acknowledged: offer → accept → receptionist verified in the room → AI stops → human live; works across many FastAPI processes |
| Resilience | Every waiting state has a Redis deadline (offer, join, AI stop, rejoin grace); LiveKit webhooks end or re-route calls when a caller, receptionist or the agent drops out; a reaper closes stale calls; the voice job shuts down cleanly on startup failure, supersession or lost supervision |
| Knowledge | Upload → S3 → transactional outbox → Celery → heading-aware chunks → pgvector + full-text → hybrid retrieval (RRF) with cited answers |
| Realtime | WebSockets with one-time tickets, per-process socket registries, Redis presence + pub/sub routing |
| Observability | OpenTelemetry in every Python process: one trace per document (upload → outbox → Celery → ingestion stages) and per call (API ↔ voice worker, STT/LLM/TTS spans), domain metrics (handoff time-to-human, reply latency, outbox/queue lag, tool errors), logs with trace ids; `grafana/otel-lgtm` locally, Grafana Alloy per environment on EKS (EBS-backed queue) → Grafana Cloud; three provisioned dashboards |

## Demo accounts (seeded)
| Role | Email | Password |
|---|---|---|
| Admin | `admin@egroup.demo` | `Admin@12345` |
| Business (Müller Haustechnik GmbH) | `owner@mueller-haustechnik.demo` | `Business@12345` |
| Receptionist — German, English (assigned) | `anna.schmidt@egroup.demo` | `Reception@123` |
| Receptionist — English, Hindi (assigned) | `ravi.kumar@egroup.demo` | `Reception@123` |
| Receptionist — German (assigned) | `lukas.weber@egroup.demo` | `Reception@123` |
| Receptionist — Spanish, English, Italian (unassigned) | `sofia.garcia@egroup.demo` | `Reception@123` |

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
container, telemetry is off. Design and acceptance criteria: [docs/plan/telemetry.md](docs/plan/telemetry.md);
production wiring (Alloy on EKS → Grafana Cloud): [docs/aws/observability.md](docs/aws/observability.md).

## Tests
```bash
cd backend
uv run pytest                                        # unit + API + integration (incl. two-process tests); LLM/S3 mocked
uv run pytest -m live                                # real gpt-5-nano / embeddings (cents)
uv run pytest -m livekit                             # real LiveKit Cloud round trips
uv run pytest tests/live/test_s3_live.py -m s3live   # real S3 bucket
uv run python -m tests.live.scenarios                # F13 multilingual voice scenarios (needs devstack --e2e --live --voice)

cd ../frontend
npm test                                             # Vitest
npm run e2e                                          # Playwright (needs devstack --e2e [--voice]); E2E_VOICE=1 for live voice
```

## Known limitations / follow-ups
- The S3 IAM user lacks `s3:DeleteObject`; uploads work, but the clean-up path on a failed DB write is best effort
  (docs/verification/F05.md).
- Median speech-end → reply latency is ~4 s from India with gpt-5-nano (`reasoning_effort=low`); see F13 for options.
