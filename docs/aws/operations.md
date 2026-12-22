# Operating the application on EKS

## Network flows
```mermaid
flowchart LR
  U[Browser] -- HTTPS / WSS --> ALB[ALB per environment<br/>AWS Load Balancer Controller]
  ALB -- "/ (SPA, runtime-config.js)" --> FE[frontend pods<br/>nginx :8080]
  ALB -- "/api/*, /ws, /webhooks/*" --> API[api pods<br/>uvicorn :8000]
  LKC[LiveKit Cloud] -- "webhook /webhooks/livekit" --> ALB
  U -- WebRTC media + signalling --> LKC
  V[voice pods] -- "worker registration, media (UDP/TCP)" --> LKC
  V -- "/internal/* (cluster DNS, token)" --> API
  V --> DG[Deepgram] & EL[ElevenLabs] & OAI[OpenAI]
  API & ING[ingestion pods] & DSP[dispatcher pod] --> RDS[(RDS Postgres)]
  API & V & ING & DSP --> RED[(ElastiCache)]
  API & ING & DSP -- Pod Identity --> S3[(S3 documents)]
  API & V & ING & DSP -- OTLP --> AL[alloy :4318] -- HTTPS --> GC[Grafana Cloud]
```
| Flow | Path |
|---|---|
| Loading the frontend | browser → ALB (HTTPS, HTTP redirected) → frontend pod; `index.html`/`runtime-config.js` no-cache, `/assets/*` immutable; sticky target group |
| Authentication | `POST /api/auth/login` → api → Postgres; JWT kept in `sessionStorage`, sent as `Authorization: Bearer` |
| API requests | same origin `/api/*` → ALB → api pod (no CORS needed; `CORS_ORIGINS` = the environment origin) |
| WebSocket events | `POST /api/realtime/ticket` → one-time ticket in Redis → `wss://<host>/ws?ticket=…` → api pod; events from other api pods arrive via Redis pub/sub; after a reconnect the UI re-fetches state (`connection.resumed`) |
| Voice call | browser gets a LiveKit token from `/api/calls/start` and connects to LiveKit Cloud directly (media never passes the ALB); LiveKit dispatches the job to a voice worker registered with the environment's `AGENT_NAME` |
| Human handoff | voice → api `/internal/calls/*` (cluster network) → Redis Lua state machine → `handoff.offered` over WebSocket to the receptionist → accept → receptionist joins the LiveKit room → agent leaves |
| External webhooks | LiveKit Cloud → `https://<host>/webhooks/livekit` (JWT-signed, deduplicated) → api |
| Document ingestion | upload → api → S3 (Pod Identity) + outbox row (same transaction) → dispatcher (`SKIP LOCKED`) → Celery (Redis broker) → ingestion → S3 → embeddings → pgvector; status events via pub/sub/WebSocket |
| Telemetry | every Python process → OTLP/HTTP → the namespace's Alloy (NetworkPolicy: only these pods) → redaction → file-backed queue on EBS → Grafana Cloud; cluster metrics: kube-state-metrics + cAdvisor → platform Alloy → Grafana Cloud |

`/internal/*` is not routed by the Ingress at all. Set `api.forwardedAllowIps` to the VPC CIDR so uvicorn takes the
client address from the ALB's `X-Forwarded-For` (rate limits per IP) and ignores what clients send themselves.

## Database migrations
Each release runs `python -m app.scripts.release` as an Argo CD **PreSync** Job before any new pod starts:
- image: the release's own backend image (same digest as the pods); credentials: `voiceai_migrator` (DDL), never the
  master user; `SEED_DEMO_DATA` only where `migrations.seedDemoData` is true and never in production (the chart forces
  false and the script refuses); the same value sets `SEED_DEMO_DOCUMENTS`, with which the API uploads the demo
  businesses' documents at startup (the Job has no S3 access; the API refuses it in production);
- concurrency: Alembic takes `pg_advisory_lock` for the run, so a retried sync, a second Job or another cluster waits;
  `lock_timeout` (10 s) makes a migration fail instead of queueing behind a busy table and blocking every query;
- failure: `backoffLimit 1`, `activeDeadlineSeconds 900`; the sync fails, the old pods keep running, the Job and its logs
  stay until the next attempt (`kubectl -n <env> logs job/voiceai-migrations`). Each migration runs in one transaction,
  so nothing half-applied stays — except non-transactional statements (`CREATE INDEX CONCURRENTLY`), see below.

### Expand and contract (required for every schema change)
Old and new pods run side by side during a rollout, and a rollback runs old code against the new schema. So:
1. **Expand** (release N): add nullable columns / new tables / new indexes; write both old and new shape; never drop,
   rename or tighten in the same release.
2. **Migrate data** (release N or N+1): backfill in batches from a Job or the dispatcher, not inside the migration
   transaction (long locks).
3. **Contract** (release N+2, after N+1 is verified in production): drop old columns, add NOT NULL/constraints.
Rules: create indexes on big tables with `CREATE INDEX CONCURRENTLY` in its own migration (`op.get_context().autocommit_block()`);
add constraints `NOT VALID` then `VALIDATE` separately; no table rewrites (`ALTER COLUMN TYPE` on large tables) in a
release migration. The existing migrations 0001–0007 created indexes together with empty tables (no lock risk).

Rollback never downgrades the schema (`alembic downgrade` is not wired anywhere). If a release must be rolled back, the
previous release still works on the expanded schema; if a migration was destructive, fix forward.

## Voice worker shutdown
Verified in the LiveKit Agents 1.8.10 source and by a container test: SIGTERM → `drain()` → the worker reports
`WS_FULL` (LiveKit stops dispatching jobs to it) → waits for running jobs up to `VOICE_DRAIN_TIMEOUT_S` → exits.
`tini` (PID 1) forwards the signal to the worker process only; the per-call job processes are not signalled.

| Event | What happens to calls |
|---|---|
| Rolling update | `maxSurge 1, maxUnavailable 0`: a new pod starts, registers (readiness `:8081/`), then an old pod drains; its calls run to the end (≤ drain timeout); grace period = drain + 60 s |
| `kubectl delete pod`, node drain (`kubectl drain`) | the same drain (SIGTERM, grace period honoured; PDB `maxUnavailable 1`) |
| Cluster Autoscaler scale-down | not evicted (`safe-to-evict: false`): the node stays until the pod is gone |
| Calls longer than the drain timeout | SIGKILL at the grace period end → the agent leaves the room; LiveKit's `participant_left` webhook and the stale-call reaper end or re-route the call (existing recovery) |
| OOM / crash | same as above (job processes die with the pod); the caller hears silence until the call is ended |
| LiveKit Cloud unreachable | the worker reconnects on its own; after the SDK's grace period readiness fails (no surge capacity counted), liveness (`/worker`) keeps passing, so calls that are still connected are not killed by a restart |
| Worker autoscaling | manual replicas today; with an HPA, scale-down = SIGTERM = drain |

Active sessions never migrate between pods. Raise `voice.drainTimeoutSeconds` if calls in the AI phase run longer than
30 minutes; the rollout of the voice Deployment then takes correspondingly longer when calls are active.

## Celery and dispatcher
- Celery: `acks_late`, `reject_on_worker_lost`, prefetch 1, visibility timeout 3600 s, hard/soft time limit 1800/1500 s,
  3 retries for transient errors, a redelivery counter (gives up after 2 redeliveries). SIGTERM = warm shutdown: running
  tasks finish; grace period 1860 s ≥ the hard limit. A task killed anyway is redelivered after the visibility
  timeout; the task is idempotent (version status check, chunks replaced, not appended). Queue name `ingestion`.
- Dispatcher: rows are claimed `FOR UPDATE SKIP LOCKED` in one transaction; publish-then-commit means a crash after the
  publish re-publishes the row (at-least-once), which the idempotent task tolerates. This is **not** exactly-once.
  Several dispatchers are safe; one is enough.
- Changing a task's signature or queue: deploy consumers that accept old and new payloads first (new optional
  arguments with defaults), then producers that send the new shape, then remove the old path after the queue drained
  (`voiceai_ingestion_queue_depth` = 0). Never rename the queue in one release: run both queues until the old one is
  empty.
- Redis/ElastiCache failover: Celery and the app reconnect with backoff; a task in flight during failover may run
  twice (idempotent). With `noeviction`, a full Redis refuses writes (alarm) instead of dropping queued tasks or locks.
- Postgres failover (Multi-AZ, ~1–2 min): requests and tasks fail transiently, pools reconnect (`pool_pre_ping`); the
  outbox keeps undispatched work.

## Database connection budget
Per process: SQLAlchemy `pool_size + max_overflow` (Helm `*.db.poolSize`/`maxOverflow` → `DB_POOL_SIZE`/`DB_MAX_OVERFLOW`).

| Workload | per pod | non-prod env (max) | production (max) |
|---|---|---|---|
| api (1 uvicorn process/pod, 5 + 5) | 10 | 3 pods + 2 surge = 50 | 10 pods + 5 surge = 150 |
| ingestion (2 Celery children × (2 + 2)) | 8 | (1 + 1 surge) × 8 = 16 | (2 + 1) × 8 = 24 |
| dispatcher (2 + 1) | 3 | 2 × 3 = 6 | 2 × 3 = 6 |
| migrations Job | 2 | 2 | 2 |
| **total** | | **74** | **182** |

Database limits: `db.t4g.small` ≈ 200 `max_connections` (RDS default formula from instance memory), `db.m7g.large`
≈ 800. `db-bootstrap.sh <acct> <env> <limit>` sets `CONNECTION LIMIT` on `voiceai_app` (80 non-prod; use 250 in
production), the CloudWatch alarm fires above the budget (`db_connections_alarm_threshold`). Raising replicas or HPA
maximums without raising this budget makes the API fail with connection errors — recompute this table first.

## Scaling
| Workload | Mechanism | Notes |
|---|---|---|
| api | HPA on CPU (70 %), min/max per environment | bounded by the connection budget; scale-down 1 pod / 2 min |
| frontend | replicas | static, cheap |
| voice | replicas | capacity ≈ calls per pod limited by CPU (LiveKit load threshold 0.7); future: KEDA/HPA on `voiceai_calls_active` (docs/aws/future.md) |
| ingestion | replicas × concurrency | watch `voiceai_ingestion_queue_depth`; future: KEDA on the Redis list length |
| dispatcher | 1 replica | watch outbox backlog (`voiceai_outbox_pending`, oldest age) |
| alloy | 1 replica per environment | see docs/aws/observability.md |
| nodes | Cluster Autoscaler (balance similar node groups, least-waste) | Terraform sets min/max only |
Initial requests/limits are estimates from local measurements (api ≈ 270 MB with 2 workers, voice ≈ 640 MB idle,
ingestion ≈ 150 MB, dispatcher ≈ 70 MB) and are **not** load-tested.

### Load testing and capacity planning (procedure)
1. In staging, generate API load (k6 or Locust) on `/api/auth/login`, list endpoints and knowledge search with the
   synthetic account; record p95 latency, CPU/memory per pod, DB connections and Redis CPU.
2. Simulated calls: run `tests/live/scenarios.py` style caller bots in parallel against staging's voice pods; record
   CPU per active call and the point where LiveKit marks the worker full.
3. Ingestion: upload N documents; record queue depth drain rate per Celery child.
4. Set requests ≈ p50 usage, limits ≈ 2× p95; HPA targets from the CPU at the latency SLO; recompute the connection
   budget; repeat after significant releases.

## WebSockets during deployments
API pods close WebSockets after `gracefulShutdownSeconds` (20 s) on SIGTERM; the ALB stops new connections to a
deregistering target. Browsers reconnect with jittered exponential backoff (0.5–30 s), obtain a new ticket and re-fetch
documents, slots and the receptionist's current call (`connection.resumed`), because Redis pub/sub does not replay
missed events. Receptionist offers and calls are also recoverable through `/api/receptionist/current-call`.

## Compatibility between versions (during a rollout both run)
REST/WebSocket contracts: additive changes only within one release; Celery payloads: see above; Redis keys and Lua
scripts: new scripts must read records written by the old code (add fields, never rename); outbox rows: new event
types only after all dispatchers understand them; voice ↔ API internal API: the API must accept the previous voice
worker's calls for one release (old voice pods drain for up to 30 min).
