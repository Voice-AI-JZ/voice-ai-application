# Migration and cutover from Railway / Vercel / Neon

Building the AWS platform and switching production to it are separate operations. Until an approved cutover, the
current production (Railway backend, Vercel frontend, Neon Postgres, Railway Redis, S3 bucket, LiveKit project,
Grafana Cloud stack) keeps running from `main`; this branch changes none of it and no cloud resource was created,
changed or deleted while implementing it.

## What exists today (from the repository and the previous deployment guide on `main`)
| Component | Today | AWS target | Data to move |
|---|---|---|---|
| Postgres 16/17 + pgvector, btree_gist | Neon (pooled URL, `DB_POOLER_MODE=transaction`) | RDS PostgreSQL 16, roles `voiceai_app`/`voiceai_migrator` | **yes**: all tables incl. `document_chunks` (vectors) and `alembic_version` |
| Redis | Railway Redis | ElastiCache (+ broker group) | no (presence, deadlines, tickets, queued tasks are transient — drained, see below) |
| Documents | S3 bucket (`S3_KEY_PREFIX=documents/prod/`), static IAM user | `voiceai-production-documents-<acct>` with Pod Identity | **yes**: objects referenced by `document_versions.s3_key` |
| Secrets | Railway variables, `.deploy/*.env` | Secrets Manager (`populate-secrets.sh`); JWT/internal token are new (all users sign in again) | provider keys (or new ones) |
| Frontend | Vercel (`VITE_*` baked) | frontend image + runtime config, same origin | – |
| Webhook | LiveKit → `https://<railway api>/webhooks/livekit` | `https://<new host>/webhooks/livekit` | reconfigure |
| Telemetry | Alloy on Railway → Grafana Cloud | Alloy per environment on EKS → same Grafana Cloud stack (new `deployment.environment` values) | – |

## Plan
**Preparation (no impact on production)**
1. Provision production (bootstrap → foundation → platform → data-production), `db-bootstrap.sh`, populate secrets,
   GitOps bootstrap, promote the release that corresponds to the commit running on Railway (or newer, verified in
   staging). Use a temporary hostname (e.g. `aws.voiceai.example.com`) and a **separate LiveKit agent name** so the
   AWS voice workers never take calls meant for Railway.
2. Rehearse the data migration into staging (same commands as below, Neon → staging RDS) and time it.
3. Copy documents ahead of time: `aws s3 sync s3://<old bucket>/documents/prod/ s3://voiceai-production-documents-<acct>/documents/`
   (run with credentials that can read the old and write the new bucket; versioning keeps a history). Then the AWS
   `S3_KEY_PREFIX` is `documents/`, so stored keys `documents/prod/<…>` must be rewritten during the database copy
   (step 6) — or keep `s3KeyPrefix: documents/prod/` in the production values and sync to the same prefix (simpler;
   recommended).

**Cutover window (controlled downtime, ~15–30 min, announced)** — required because two dispatcher/worker fleets on two
databases would duplicate or lose outbox and ingestion work, and active calls cannot move between platforms.
4. Put the old frontend into maintenance (Vercel: deploy a maintenance page) and stop new calls; wait for active calls
   to end (`voiceai_calls_by_state`) — or end them.
5. Stop Railway `dispatcher` and `ingestion` after the outbox is empty (`SELECT count(*) FROM outbox_events WHERE status='pending'`)
   and the Celery queue drained; stop `api` and `voice`. From now on nothing writes to Neon.
6. Copy the database (from the admin host; `pg_dump` 16+ client):
   ```bash
   pg_dump "$NEON_DIRECT_URL" --format=custom --no-owner --no-privileges --exclude-schema=neon --file voiceai.dump
   pg_restore --dbname "postgresql://voiceai_admin@<rds host>/voiceai?sslmode=verify-full&sslrootcert=rds.pem" \
     --no-owner --no-privileges --single-transaction voiceai.dump
   infrastructure/scripts/db-bootstrap.sh <prod acct> production 250    # ownership to voiceai_migrator, grants
   ```
   (Use Neon's direct endpoint, not `-pooler`. Extensions exist already — created by db-bootstrap — so restore errors
   about `CREATE EXTENSION` are expected and harmless with `--no-owner`; check the output.)
7. Validate: row counts per table equal on both sides; `SELECT count(*) FROM document_chunks WHERE embedding IS NULL` = 0;
   `alembic current` = head; a vector search returns the same top hit for a sample query; sample `s3_key`s exist in
   the new bucket.
8. Sync the AWS release once (PreSync migration is a no-op at head), smoke test passes.
9. Switch DNS of the production hostname to the ALB (Terraform `create_dns_record = true`, low TTL set a day before),
   update the LiveKit webhook URL and the agent name back to production's, update CORS/hosts if the hostname changed.
10. Remove the maintenance page by pointing users to the new hostname (or the DNS switch does it). Watch dashboards
    and alerts for an hour.

**Abort / rollback (before step 9 or within the window)**: start Railway `api`, `voice`, `dispatcher`, `ingestion` again
(Neon still has all data, nothing was written to it after step 5), revert DNS/webhook, remove the maintenance page.
After users wrote to RDS, rolling back means copying RDS back to Neon (same commands reversed) — decide a cut-off.

**After a stable week**: remove the Railway services and Vercel project, delete the Railway Redis, retire the static S3
IAM user, archive the Neon project (keep a final dump), delete `.deploy/` files locally. Only then mark the Railway/Vercel
configuration on `main` as removed (this branch already removed it).

## Things to account for
- Existing user sessions: the new JWT secret invalidates them (users sign in again); WebSocket clients reconnect.
- Queued tasks / outbox: drained before the copy (step 5); nothing in Redis needs to move.
- LiveKit: a call in progress during the switch is lost; webhooks for old rooms may arrive at the new API (ignored:
  unknown rooms).
- Demo accounts: they come along with the data (intentional for this project); the production migration Job never seeds.
- pgvector versions: RDS 16 ships pgvector ≥ 0.8; the `vector(1536)` column type and HNSW/IVFFlat indexes restore as is.
