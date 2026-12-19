# Voice-AI Receptionist — Plan & Architecture

A hybrid AI phone receptionist for small businesses, modelled on the eGroup/Audelia flow: a caller "phones" a
business, an AI voice agent answers with the business's knowledge and tools, and — when needed — hands the live call
to a human receptionist who speaks the caller's language, together with the conversation so far.

Real German telephony needs business address verification, so calls are **simulated from the browser**. The voice path
is still the real one: browser ⇄ LiveKit ⇄ Python voice agent (Deepgram → LLM → ElevenLabs).

## 1. Process architecture

```
                        ┌────────────────────────── React SPA (Vite) ───────────────────────────┐
                        │ Call simulator │ Admin dashboard │ Business dashboard │ Receptionist   │
                        └──────┬─────────────────┬──────────────────────────────────┬──────────┘
                    HTTPS (REST)│        WSS (/ws, ticket auth)            WebRTC audio│
                               ▼                 ▼                                   ▼
                    ┌────────────────── nginx LB (dev) / AWS ALB ──┐        ┌──────────────────┐
                    │  FastAPI process A      FastAPI process B    │        │  LiveKit Cloud    │
                    │  (own WS registry)      (own WS registry)    │        │  room per call    │
                    └───────┬───────────────────────┬──────────────┘        └────────┬─────────┘
                            │                       │                                │ audio
              SQLAlchemy    │   Redis: presence, call routing hashes,     ┌──────────▼─────────┐
                            │   pub/sub channels api:{proc} voice:{vs},   │ LiveKit voice worker│
                            │   Celery broker, WS tickets                 │ Deepgram→LLM→11Labs │
                            ▼                       ▲                     │ tools → /internal   │
                ┌──────────────────────┐            │                     └────────────────────┘
                │ PostgreSQL + pgvector│◄──┐        │
                │ (+ outbox table)     │   │  ┌─────┴──────────┐    ┌──────────────────────┐
                └──────────────────────┘   └──┤ Outbox         ├───►│ Celery ingestion     │──► S3
                                              │ dispatcher     │    │ worker (chunk/embed) │
                                              └────────────────┘    └──────────────────────┘
```

| Process | Responsibility |
|---|---|
| **FastAPI** (≥2 processes) | REST APIs, auth, S3 upload, receptionist/business WebSockets, handoff orchestration, LiveKit tokens |
| **Voice worker** (LiveKit Agents) | One AgentSession per call; STT/LLM/TTS; tools call FastAPI `/internal/*` |
| **Outbox dispatcher** | Polls `outbox` rows (`FOR UPDATE SKIP LOCKED`), enqueues Celery tasks |
| **Celery ingestion worker** | Download from S3, extract, chunk, embed, store in pgvector, mark version ready |
| **Postgres + pgvector** | Source of truth: users, businesses, slots, bookings, calls, transcripts, documents, chunks |
| **Redis** | Presence (TTL), busy flags, call routing hash, per-process & per-voice-session pub/sub channels, Celery broker |

## 2. Key flows

### 2.1 Call start (customer simulator)
1. Home page lists simulated lines: dummy customer number + **registered** business number.
2. `POST /api/calls/start {customerPhoneNumber, businessPhoneNumber}` → 404 if the business number is not registered.
3. FastAPI creates `calls` row + Redis hash `call:{id}` (`state=initiated`, `room_name`), returns LiveKit URL, a
   customer token for room `call-{id}` (token carries an explicit **agent dispatch** with `{call_id}` metadata) and a
   call-scoped `customerAccessToken` (for hang-up).
4. Browser joins the room; LiveKit dispatches the voice agent into it.

### 2.2 Voice session
1. Worker creates `voice_session_id`, subscribes to `voice:{voice_session_id}`, then
   `POST /internal/calls/{id}/worker-ready` → Redis `call:{id}.voice_session_id`, `state=ai_active`.
2. Loads business context (`GET /internal/calls/{id}/context`), greets, detects language and confirms the preferred
   language, collects name/email/phone/concern.
3. Tools: `get_available_slots(date)`, `get_next_available_slots()`, `book_appointment(...)`,
   `save_customer_details(...)`, `search_knowledge_base(query)`, `request_human_handoff(reason, preferred_language,
   customer_concern)`. Each tool calls FastAPI `/internal/*`, which reuses the same service functions as the
   receptionist UI.
4. Every user/agent turn is persisted to `call_transcript_entries`.

### 2.3 Handoff (multi-process safe) — faithful to the design discussion
```
Voice session ──HTTP──► FastAPI B: /internal/calls/{id}/request-handoff {preferred_language,...}
FastAPI B: eligible = assigned to business ∧ speaks language (Postgres)
           for each: Lua CLAIM (call.state==ai_active ∧ presence exists ∧ ¬busy) → busy:{rid}=handoff_id,
                     call.state=offered → PUBLISH api:{presence.process_id} {connection_id, handoff.offered}
FastAPI A (owns the receptionist's socket) ──WS──► Receptionist React: ringing (green / red)
Receptionist: POST /accept  (offered→joining, LiveKit token)  → joins room muted
              POST /receptionist-ready (server verifies participant via LiveKit API; joining→human_connecting)
FastAPI ──PUBLISH voice:{voice_session_id} receptionist.ready──► Voice session: says transfer line, disables
              audio, interrupts, closes → POST /internal/calls/{id}/ai-stopped
FastAPI: human_connecting→human_active ──PUBLISH api:{proc}──► Receptionist unmutes; customer hears human
```
- Offers expire after `HANDOFF_OFFER_TIMEOUT_S` (default 20 s); decline/timeout → release busy (handoff-id checked) →
  next candidate; none left → `state=ai_active`, publish `handoff.failed` to the voice session → AI apologises and
  offers a callback appointment.
- Voice control listener reconciles from the Redis hash every 2 s, so a lost pub/sub message cannot leave the AI
  talking over the human.
- Postgres is the durable record (call status, events, transcript); Redis holds live routing state.

### 2.4 Document ingestion
React → FastAPI (multipart) → S3 `put_object` (SSE) → **one Postgres transaction**: `documents`, `document_versions`
(`uploaded`), `outbox` (`document.ingest`). If the DB write fails the S3 object is deleted (compensation).
Dispatcher → Celery queue `ingestion` (Redis) → worker: `processing` → extract → heading-aware token chunks with
contextual headers → embeddings → replace chunks for that version (idempotent) → `ready` + activate version (or
`failed`). Each transition is published to Redis → FastAPI → business owner's WebSocket.

### 2.5 Hybrid RAG retrieval
Business-scoped, active-ready-version only: pgvector cosine top-k ∪ Postgres full-text (`websearch_to_tsquery`, `simple`
config for multilingual text) top-k → Reciprocal Rank Fusion (k=60) → optional LLM rerank → optional grounded answer
with citations. Shared by the voice agent tool and the receptionist search bar.

## 3. Technology decisions

| Concern | Choice | Notes |
|---|---|---|
| Frontend | React 18 + Vite + TypeScript, React Router, `livekit-client` + `@livekit/components-react` | One SPA, role routes |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2 (async, asyncpg), Alembic (psycopg sync), Pydantic v2 | plain `postgresql://` URLs, normalised to asyncpg |
| Auth | Argon2 password hashing, JWT (HS256) bearer, role claim; WS via one-time Redis ticket | Login rate limit |
| Realtime | Native FastAPI WebSockets + Redis pub/sub (`api:{process_id}`, `voice:{voice_session_id}`) | Presence TTL 45 s, heartbeat 15 s |
| Voice | LiveKit Agents (Python), Deepgram `nova-3` (`multi`), OpenAI `gpt-5-nano`, ElevenLabs `eleven_flash_v2_5`, Silero VAD | |
| LLM (cheapest) | `gpt-5-nano` ($0.05 / $0.40 per 1M tok), `reasoning_effort=minimal` | Mocked in tests & dev utilities |
| Embeddings (cheapest) | `text-embedding-3-small` (1536-d) | Deterministic hashing mock in tests |
| Storage | AWS S3 via boto3, SSE-S3, presigned GET for downloads | `moto` in tests |
| Queue | Celery 5 + Redis broker, `acks_late`, retries with backoff | Windows dev: `--pool=solo` |
| DB | PostgreSQL 16 + pgvector (HNSW cosine), `btree_gist` exclusion constraint for slot overlap | Amazon RDS on AWS |
| Tests | pytest (+pytest-asyncio, respx, moto), Vitest + Testing Library, Playwright (Chromium fake media) | |

### Mocking policy
- `LLM_PROVIDER=mock|openai` — backend LLM utilities (rerank, answer synthesis). **Dev & tests default: mock.**
- `EMBEDDING_PROVIDER=mock|openai` — tests: mock; dev: openai (≈$0.02 per 1M tokens). The embedding model is stored
  per chunk and retrieval filters by the active model so mock and real vectors never mix.
- `VOICE_LLM_PROVIDER=mock|openai` — the voice agent can run with a scripted, keyword-driven fake LLM (real STT/TTS) so
  the full voice/handoff flow is testable cheaply. Final scenario verification (F13) uses the real `gpt-5-nano`.
- Live (paid) tests are marked `@pytest.mark.live` and run deliberately, never in the default suite.

## 4. Local development topology

| Service | Port |
|---|---|
| Postgres + pgvector (docker) | 55432 |
| Redis (docker) | 46379 |
| FastAPI process A / B | 8000 / 8001 |
| nginx round-robin LB over A+B (docker, profile `lb`) | 58080 |
| Vite dev server | 5173 |

Secrets are read from `secrets.txt` (repo root, git-ignored) and/or environment variables; environment wins.

## 5. Seed data (idempotent `python -m app.scripts.seed`)

| Role | Email | Password | Notes |
|---|---|---|---|
| Admin | `admin@egroup.demo` | `Admin@12345` | prefilled on admin login |
| Business | `owner@mueller-haustechnik.demo` | `Business@12345` | Müller Haustechnik GmbH, Berlin; numbers +49 30 23125 100 (Main), +49 30 23125 101 (Emergency); customer languages de, en, hi, es |
| Receptionist | `anna.schmidt@egroup.demo` | `Reception@123` | German, English — **assigned**, prefilled on receptionist login |
| Receptionist | `ravi.kumar@egroup.demo` | `Reception@123` | English, Hindi — assigned |
| Receptionist | `lukas.weber@egroup.demo` | `Reception@123` | German — assigned |
| Receptionist | `sofia.garcia@egroup.demo` | `Reception@123` | Spanish, English, Italian — **unassigned** (shows the default state) |

Dummy numbers use the Bundesnetzagentur ranges reserved for film/TV (e.g. 030 23125 xxx, 040 66969 xxx) so no real
subscriber is ever shown. Prefilled credentials are controlled by `VITE_DEMO_PREFILL` (on in dev, **must be off in
production**).

## 6. Feature roadmap (each = spec → frozen AC → implement → test → verify → commit)

| # | Feature | File |
|---|---|---|
| F00 | Foundation: repo, docker, config, health, test harness | [F00](../features/F00-foundation.md) |
| F01 | Auth, data model, seed accounts, role logins | [F01](../features/F01-auth-and-seed.md) |
| F02 | Admin dashboard: receptionists, languages, assignments; receptionist password change | [F02](../features/F02-admin-dashboard.md) |
| F03 | Business dashboard: profile, phone numbers, appointment slots | [F03](../features/F03-business-slots.md) |
| F04 | Receptionist workspace: assigned businesses, booking/unbooking | [F04](../features/F04-receptionist-booking.md) |
| F05 | Knowledge base upload to S3, listing, download | [F05](../features/F05-kb-upload.md) |
| F06 | Outbox dispatcher + Celery ingestion (chunk/embed/pgvector) | [F06](../features/F06-ingestion-pipeline.md) |
| F07 | Realtime gateway: WS tickets, per-process registry, Redis routing, presence, live doc status | [F07](../features/F07-realtime-gateway.md) |
| F08 | Hybrid RAG retrieval + receptionist knowledge search | [F08](../features/F08-hybrid-rag.md) |
| F09 | Call simulator + call session start (LiveKit room & token) | [F09](../features/F09-call-simulation.md) |
| F10 | LiveKit voice agent with tools, language handling, transcript persistence | [F10](../features/F10-voice-agent.md) |
| F11 | Handoff orchestration (language-aware, atomic, acknowledged) | [F11](../features/F11-handoff-orchestration.md) |
| F12 | Receptionist live-call UI (ring, accept, context, booking) | [F12](../features/F12-receptionist-live-call.md) |
| F13 | Live end-to-end scenario verification (real voice pipeline) | [F13](../features/F13-live-e2e-scenarios.md) |
| F14 | Deployment readiness of the first hosted deployment (superseded by the [AWS deployment](../aws/README.md)) | [F14](../features/F14-deployment-readiness.md) |

## 7. Working agreement
- Acceptance criteria in `docs/features/*.md` are frozen at the planning commit. Results go to
  `docs/verification/Fxx.md` (what ran, evidence, pass/fail per AC). A failing AC means another iteration, never an
  edited AC.
- Every feature ends with all suites green (unit, API, integration, e2e as applicable) and one commit.
- Practices flagged up-front (deviations from the literal brief, chosen for safety):
  1. Uploads go browser → FastAPI → S3 (credentials never reach the browser); S3 + Postgres cannot share a
     transaction, so the outbox row is written in the DB transaction after S3 confirms, with compensation on failure.
  2. Prefilled demo credentials are a dev-only flag.
  3. WebSockets authenticate with a one-time, 30-second ticket instead of a long-lived JWT in the URL.
  4. A slot with an active booking cannot be deleted by the owner until it is unbooked (prevents silently dropping a
     customer's appointment).
  5. JWTs live in `sessionStorage` (chosen when frontend and API ran on separate sites, where httpOnly cookies are
     brittle); short expiry and strict CSP are the mitigations. On AWS both are served from one origin, so httpOnly
     cookies are now possible — a follow-up.
