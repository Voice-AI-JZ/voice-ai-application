"""Knowledge documents of the seeded demo businesses (non-production environments only).

The demo businesses are created by the seed in the migration Job, which has no access to the documents bucket. The
API is the only workload allowed to write it, so with SEED_DEMO_DOCUMENTS=true each API process runs this once at
startup: the bundled Markdown files of every demo business go through the normal upload path (S3 object, document
rows, ingest outbox event), and the ingestion worker chunks and embeds them like any other upload.

- Only a demo business that has no document at all gets them, so a document its owner deleted does not come back on
  the next restart (deleting every document of the business does bring them back).
- A transaction-scoped Postgres advisory lock lets one process at a time do it (also behind a transaction-mode
  pooler); the others skip.
- Refused in production: the demo accounts have published passwords.
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import Settings
from app.models.identity import Business, User
from app.models.knowledge import Document
from app.scripts.seed import BUSINESSES, SeedBusiness, seeding_refused
from app.services.documents import upload_document
from app.services.storage import S3Storage

logger = logging.getLogger(__name__)

DOCUMENTS_DIR = Path(__file__).resolve().parents[1] / "demo_data" / "documents"
ADVISORY_LOCK_ID = 7_340_112_026  # constant; only this task takes it


def bundled_documents(business_key: str) -> list[Path]:
    folder = DOCUMENTS_DIR / business_key
    return sorted(folder.glob("*.md")) if folder.is_dir() else []


async def seed_demo_documents(
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: S3Storage,
    settings: Settings,
) -> dict[str, int] | None:
    """Upload the bundled documents. Returns the number uploaded per business key, or None when another process is
    doing it right now."""
    refused = seeding_refused(settings)
    if refused:
        raise RuntimeError(refused)
    # The lock lives as long as this transaction, on a connection held for the whole run; the uploads use their own
    # sessions and commit independently.
    async with engine.connect() as lock_conn, lock_conn.begin():
        if not await lock_conn.scalar(select(func.pg_try_advisory_xact_lock(ADVISORY_LOCK_ID))):
            return None
        return {
            spec.key: await _seed_business(sessionmaker, storage, spec)
            for spec in BUSINESSES
            if bundled_documents(spec.key)
        }


async def _seed_business(sessionmaker: async_sessionmaker[AsyncSession], storage: S3Storage, spec: SeedBusiness) -> int:
    async with sessionmaker() as session:
        row = (
            await session.execute(
                select(Business.id, User.id)
                .join(User, User.id == Business.owner_user_id)
                .where(User.email == spec.owner_email)
            )
        ).first()
        if row is None:  # the seed has not created this business
            return 0
        business_id, owner_id = row
        if await session.scalar(select(Document.id).where(Document.business_id == business_id).limit(1)):
            return 0
        files = bundled_documents(spec.key)
        for path in files:
            await upload_document(
                session,
                storage,
                business_id=business_id,
                uploaded_by=owner_id,
                filename=path.name,
                data=path.read_bytes(),
            )
        return len(files)
