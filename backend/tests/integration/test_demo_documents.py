"""Demo knowledge documents: uploaded by the API process for the seeded demo businesses (SEED_DEMO_DOCUMENTS),
against real Postgres and moto S3."""

from __future__ import annotations

import asyncio
import logging
import uuid
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import create_engine_for, create_sessionmaker
from app.main import _seed_demo_documents
from app.models.identity import Business, User
from app.models.knowledge import Document, DocumentStatus, DocumentVersion, OutboxEvent, OutboxStatus
from app.rag.embeddings import MockEmbedder
from app.scripts.seed import BUSINESSES, NORTHGATE_AUTO, RIVERSIDE_DENTAL, SeedBusiness
from app.services.demo_documents import ADVISORY_LOCK_ID, bundled_documents, seed_demo_documents
from app.services.storage import S3Storage
from app.workers.ingestion import IngestionDeps, run_ingestion
from tests.factories import sync_engine

pytestmark = pytest.mark.usefixtures("seeded", "mock_s3")

UK = (RIVERSIDE_DENTAL, NORTHGATE_AUTO)


def _business_id(engine: sa.Engine, spec: SeedBusiness) -> uuid.UUID:
    with Session(engine) as session:
        return session.scalar(
            sa.select(Business.id).join(User, User.id == Business.owner_user_id).where(User.email == spec.owner_email)
        )


def _documents(engine: sa.Engine, spec: SeedBusiness) -> list[tuple[Document, DocumentVersion]]:
    with Session(engine) as session:
        return list(
            session.execute(
                sa.select(Document, DocumentVersion)
                .join(DocumentVersion, DocumentVersion.document_id == Document.id)
                .where(Document.business_id == _business_id(engine, spec))
                .order_by(Document.filename)
            ).all()
        )


@pytest.fixture
def engine():
    eng = sync_engine()
    yield eng
    eng.dispose()


@pytest.fixture
async def db():
    eng = create_engine_for(get_settings())
    yield eng, create_sessionmaker(eng)
    await eng.dispose()


@pytest.fixture(autouse=True)
def no_demo_documents_left(engine):
    """Every test starts without demo documents and leaves no documents or outbox rows behind for other tests."""

    def clear() -> None:
        ids = [_business_id(engine, spec) for spec in UK]
        with Session(engine) as session, session.begin():
            versions = (
                sa.select(DocumentVersion.id)
                .join(Document, Document.id == DocumentVersion.document_id)
                .where(Document.business_id.in_(ids))
            )
            session.execute(sa.delete(OutboxEvent).where(OutboxEvent.aggregate_id.in_(versions)))
            session.execute(sa.delete(Document).where(Document.business_id.in_(ids)))

    clear()
    yield
    clear()


def test_every_uk_business_has_bundled_documents() -> None:
    for spec in UK:
        files = bundled_documents(spec.key)
        assert len(files) >= 3, spec.key
        for path in files:
            text = path.read_text(encoding="utf-8")
            assert text.startswith("# ") and spec.profile["name"] in text.splitlines()[0], path.name
    assert {spec.key for spec in BUSINESSES if bundled_documents(spec.key)} == {spec.key for spec in UK}


async def test_two_racing_processes_upload_each_document_once(db, engine) -> None:
    async_engine, sessionmaker = db
    storage = S3Storage(get_settings())
    settings = get_settings()

    results = await asyncio.gather(
        seed_demo_documents(async_engine, sessionmaker, storage, settings),
        seed_demo_documents(async_engine, sessionmaker, storage, settings),
    )
    uploaded = [r for r in results if r is not None]
    assert uploaded, results
    expected = {spec.key: len(bundled_documents(spec.key)) for spec in UK}
    assert {key: sum(r.get(key, 0) for r in uploaded) for key in expected} == expected

    for spec in UK:
        rows = _documents(engine, spec)
        assert [d.filename for d, _ in rows] == [p.name for p in bundled_documents(spec.key)]  # no duplicates
        with Session(engine) as session:
            owner_id = session.scalar(sa.select(User.id).where(User.email == spec.owner_email))
        for document, version in rows:
            assert document.uploaded_by == owner_id and document.content_type.startswith("text/markdown")
            assert version.status == DocumentStatus.uploaded
            head = storage.client.head_object(Bucket=storage.bucket, Key=version.s3_key)
            assert head["ContentLength"] == version.size_bytes
            with Session(engine) as session:
                [event] = session.scalars(sa.select(OutboxEvent).where(OutboxEvent.aggregate_id == version.id)).all()
                assert event.event_type == "document.ingest" and event.status == OutboxStatus.pending

    # A business that already has documents gets no more: the next restart changes nothing.
    again = await seed_demo_documents(async_engine, sessionmaker, storage, settings)
    assert again == {spec.key: 0 for spec in UK}


async def test_an_owner_deletion_is_not_undone(db, engine) -> None:
    async_engine, sessionmaker = db
    storage = S3Storage(get_settings())
    await seed_demo_documents(async_engine, sessionmaker, storage, get_settings())
    first, *rest = _documents(engine, RIVERSIDE_DENTAL)
    with Session(engine) as session, session.begin():
        session.execute(sa.delete(Document).where(Document.id == first[0].id))

    assert await seed_demo_documents(async_engine, sessionmaker, storage, get_settings()) == {
        spec.key: 0 for spec in UK
    }
    assert len(_documents(engine, RIVERSIDE_DENTAL)) == len(rest)


async def test_skips_while_another_process_holds_the_lock(db, engine) -> None:
    async_engine, sessionmaker = db
    with engine.connect() as other, other.begin():
        assert other.scalar(sa.select(sa.func.pg_try_advisory_xact_lock(ADVISORY_LOCK_ID)))
        result = await seed_demo_documents(async_engine, sessionmaker, S3Storage(get_settings()), get_settings())
    assert result is None
    assert all(not _documents(engine, spec) for spec in UK)


async def test_refused_in_production(db) -> None:
    async_engine, sessionmaker = db
    production = Settings(_env_file=None, deployment_environment="production", seed_demo_documents=True)
    with pytest.raises(RuntimeError, match="production"):
        await seed_demo_documents(async_engine, sessionmaker, S3Storage(get_settings()), production)
    problems = Settings(
        _env_file=None, app_env="production", deployment_environment="production", seed_demo_documents=True
    ).production_problems()
    assert any("SEED_DEMO_DOCUMENTS" in p for p in problems)
    dev = Settings(_env_file=None, app_env="production", deployment_environment="dev", seed_demo_documents=True)
    assert not any("SEED_DEMO_DOCUMENTS" in p for p in dev.production_problems())


async def test_the_startup_task_never_fails_the_api(db, engine, caplog) -> None:
    async_engine, sessionmaker = db
    production = Settings(_env_file=None, deployment_environment="production", s3_bucket_name="voiceai-test-bucket")
    app = SimpleNamespace(state=SimpleNamespace(settings=production, engine=async_engine, sessionmaker=sessionmaker))
    with caplog.at_level(logging.ERROR, logger="voiceai"):
        await _seed_demo_documents(app)  # refused: logged, not raised
    assert "Demo documents could not be uploaded" in caplog.text
    assert all(not _documents(engine, spec) for spec in UK)

    app.state.settings = get_settings()
    with caplog.at_level(logging.INFO, logger="voiceai"):
        await _seed_demo_documents(app)
    assert "Demo documents uploaded: riverside-dental +3, northgate-auto +3" in caplog.text
    assert isinstance(app.state.storage, S3Storage)


async def test_bundled_documents_are_ingested(db, engine) -> None:
    async_engine, sessionmaker = db
    storage = S3Storage(get_settings())
    await seed_demo_documents(async_engine, sessionmaker, storage, get_settings())
    deps = IngestionDeps(engine=engine, storage=storage, embedder=MockEmbedder(), publish=lambda *_: None)
    for spec in UK:
        for document, version in _documents(engine, spec):
            assert run_ingestion(str(version.id), deps) == "ready", document.filename
        for document, version in _documents(engine, spec):
            assert version.status == DocumentStatus.ready and version.chunk_count > 0, document.filename
