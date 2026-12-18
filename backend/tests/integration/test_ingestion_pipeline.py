"""Dispatcher + ingestion against real Postgres/pgvector and moto S3 (mock embeddings)."""

from __future__ import annotations

import threading
import uuid
from collections import Counter

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.chunks import DocumentChunk
from app.models.knowledge import Document, DocumentStatus, DocumentVersion, OutboxEvent, OutboxStatus
from app.rag.embeddings import MockEmbedder, TransientEmbeddingError
from app.services.storage import S3Storage
from app.workers import ingestion
from app.workers.dispatcher import dispatch_once
from app.workers.ingestion import (
    IngestionDeps,
    PermanentIngestionError,
    TransientIngestionError,
    run_ingestion,
)
from tests.factories import seeded_business_id, sync_engine
from tests.fixtures_files import MARKDOWN_FAQ, make_pdf
from tests.helpers import auth, login

pytestmark = pytest.mark.usefixtures("seeded")


class Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []
        self.lock = threading.Lock()

    def __call__(self, business_id: str, payload: dict) -> None:
        with self.lock:
            self.events.append((business_id, payload))

    def statuses(self, document_id: str) -> list[str]:
        return [p["status"] for _, p in self.events if p["document_id"] == document_id]


@pytest.fixture
def engine():
    eng = sync_engine()
    yield eng
    eng.dispose()


def _deps(engine, recorder, embedder=None) -> IngestionDeps:
    return IngestionDeps(
        engine=engine, storage=S3Storage(get_settings()), embedder=embedder or MockEmbedder(), publish=recorder
    )


async def _upload(client, filename: str, data: bytes) -> dict:
    owner = await login(client, "business")
    r = await client.post("/api/business/documents", files={"file": (filename, data)}, headers=auth(owner))
    assert r.status_code == 201, r.text
    return r.json()


def _version(engine, document_id: str) -> DocumentVersion:
    with Session(engine) as session:
        return session.scalar(sa.select(DocumentVersion).where(DocumentVersion.document_id == uuid.UUID(document_id)))


def _drain_pending(engine) -> None:
    """Mark leftovers from other tests as dispatched so each test only sees its own outbox rows."""
    with Session(engine) as session, session.begin():
        session.execute(
            sa.update(OutboxEvent)
            .where(OutboxEvent.status == OutboxStatus.pending)
            .values(status=OutboxStatus.dispatched)
        )


async def test_telemetry_follows_a_document_through_outbox_and_ingestion(client, engine, telemetry) -> None:
    """AC-T4: upload, dispatch and ingestion share one trace; waits and stages are measured."""
    recorder = Recorder()
    doc = await _upload(client, "faq.md", MARKDOWN_FAQ)
    [upload_span] = telemetry.finished_spans("document.upload", document_id=doc["id"])
    assert upload_span.attributes["document.kind"] == "md" and upload_span.attributes["document.size_bytes"] > 0
    assert upload_span.parent is not None  # under the FastAPI server span of the upload request
    with Session(engine) as session:
        [event] = session.scalars(
            sa.select(OutboxEvent).where(OutboxEvent.aggregate_id == uuid.UUID(upload_span.attributes["version_id"]))
        ).all()
        assert event.payload["trace"]["traceparent"].split("-")[1] == f"{upload_span.context.trace_id:032x}"

    enqueued: list[str] = []
    version_id = upload_span.attributes["version_id"]
    stage_counts_before = telemetry.histogram_count("voiceai.ingestion.stage_duration", stage="embed")
    assert dispatch_once(engine, enqueued.append, recorder) >= 1  # earlier tests may have left pending rows too
    assert version_id in enqueued
    enqueued = [version_id]
    [dispatch_span] = telemetry.finished_spans("outbox.dispatch", version_id=version_id)
    assert dispatch_span.context.trace_id == upload_span.context.trace_id  # one trace across the processes
    assert dispatch_span.parent.span_id == upload_span.context.span_id
    assert (
        dispatch_span.attributes["outbox.wait_s"] >= 0
        and dispatch_span.attributes["outbox.event_type"] == "document.ingest"
    )
    assert telemetry.histogram_count("voiceai.outbox.wait", event_type="document.ingest") >= 1
    assert telemetry.counter("voiceai.outbox.dispatched", event_type="document.ingest", result="ok") >= 1

    assert run_ingestion(enqueued[0], _deps(engine, recorder)) == "ready"
    [run_span] = telemetry.finished_spans("ingestion.run", version_id=enqueued[0])
    assert run_span.attributes["ingestion.result"] == "ready" and run_span.attributes["document.chunks"] > 0
    stages = {
        s.name
        for s in telemetry.finished_spans()
        if s.parent is not None and s.parent.span_id == run_span.context.span_id
    }
    assert {
        "ingestion.download",
        "ingestion.extract",
        "ingestion.chunk",
        "ingestion.embed",
        "ingestion.store",
    } <= stages
    assert telemetry.histogram_count("voiceai.ingestion.stage_duration", stage="embed") == stage_counts_before + 1
    assert telemetry.counter("voiceai.ingestion.jobs", result="ready") >= 1
    assert telemetry.histogram_count("voiceai.ingestion.chunks") >= 1
    # No document content in any exported attribute.
    for span in telemetry.finished_spans():
        for key, value in span.attributes.items():
            assert "Warranty" not in str(value), (span.name, key)


async def test_upload_dispatch_ingest_ready(client, engine) -> None:
    _drain_pending(engine)
    doc = await _upload(client, "faq.md", MARKDOWN_FAQ.encode())
    recorder, enqueued = Recorder(), []

    assert dispatch_once(engine, enqueued.append, recorder) == 1
    version = _version(engine, doc["id"])
    assert enqueued == [str(version.id)]
    assert version.status == DocumentStatus.queued

    assert run_ingestion(enqueued[0], _deps(engine, recorder)) == "ready"
    assert recorder.statuses(doc["id"]) == ["queued", "processing", "ready"]
    assert all(bid == seeded_business_id() for bid, _ in recorder.events)

    with Session(engine) as session:
        version = session.get(DocumentVersion, version.id)
        document = session.get(Document, version.document_id)
        chunks = session.scalars(sa.select(DocumentChunk).where(DocumentChunk.document_version_id == version.id)).all()
        tsv_populated = session.scalar(
            sa.select(sa.func.count()).where(
                DocumentChunk.document_version_id == version.id, DocumentChunk.tsv.is_not(None)
            )
        )
        outbox = session.scalar(sa.select(OutboxEvent).where(OutboxEvent.aggregate_id == version.id))
    assert version.status == DocumentStatus.ready
    assert version.chunk_count == len(chunks) >= 1
    assert version.embedding_model == "mock-hash-embedding-v1"
    assert document.active_version_id == version.id
    assert outbox.status == OutboxStatus.dispatched
    for chunk in chunks:
        assert str(chunk.business_id) == seeded_business_id()
        assert str(chunk.document_id) == doc["id"]
        assert chunk.content.startswith("Document: faq.md")
        assert chunk.token_count <= 450
        assert len(chunk.embedding) == 1536
        assert chunk.embedding_model == "mock-hash-embedding-v1"
    assert tsv_populated == len(chunks)

    # idempotent: re-running (e.g. a redelivered message) changes nothing
    assert run_ingestion(str(version.id), _deps(engine, recorder)) == "already-ready"
    with Session(engine) as session:
        session.execute(sa.update(DocumentVersion).where(DocumentVersion.id == version.id).values(status="processing"))
        session.commit()
    assert run_ingestion(str(version.id), _deps(engine, recorder)) == "ready"
    with Session(engine) as session:
        count = session.scalar(
            sa.select(sa.func.count()).select_from(DocumentChunk).where(DocumentChunk.document_version_id == version.id)
        )
    assert count == len(chunks)


async def test_concurrent_dispatchers_enqueue_each_row_once(client, engine) -> None:
    _drain_pending(engine)
    docs = [await _upload(client, f"note-{i}.txt", f"Note number {i} about heating.".encode()) for i in range(12)]
    enqueued: list[str] = []
    lock = threading.Lock()

    def enqueue(version_id: str) -> None:
        with lock:
            enqueued.append(version_id)

    barrier = threading.Barrier(3)

    def worker() -> None:
        eng = sync_engine()
        barrier.wait()
        while dispatch_once(eng, enqueue, lambda *_: None, batch_size=3):
            pass
        eng.dispose()

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(enqueued) == len(docs)
    assert Counter(enqueued).most_common(1)[0][1] == 1  # no duplicates


async def test_broker_failure_backs_off_and_keeps_row(client, engine) -> None:
    _drain_pending(engine)
    doc = await _upload(client, "retry.txt", b"Retry me later")

    def broken(_vid: str) -> None:
        raise ConnectionError("redis down")

    assert dispatch_once(engine, broken, lambda *_: None) == 0
    with Session(engine) as session:
        version = session.scalar(sa.select(DocumentVersion).where(DocumentVersion.document_id == uuid.UUID(doc["id"])))
        event = session.scalar(sa.select(OutboxEvent).where(OutboxEvent.aggregate_id == version.id))
    assert event.status == OutboxStatus.pending
    assert event.attempts == 1
    assert "redis down" in event.last_error
    assert version.status == DocumentStatus.uploaded
    # not due yet → a second pass does nothing
    assert dispatch_once(engine, lambda _v: None, lambda *_: None) == 0


async def test_no_extractable_text_is_permanent_failure(client, engine) -> None:
    doc = await _upload(client, "blank.pdf", make_pdf([]))
    version = _version(engine, doc["id"])
    recorder = Recorder()
    with pytest.raises(PermanentIngestionError, match="No extractable text"):
        run_ingestion(str(version.id), _deps(engine, recorder))
    ingestion.fail_version(str(version.id), "No extractable text", _deps(engine, recorder))
    version = _version(engine, doc["id"])
    assert version.status == DocumentStatus.failed
    assert version.error == "No extractable text"
    assert recorder.statuses(doc["id"]) == ["processing", "failed"]


class FlakyEmbedder(MockEmbedder):
    def embed_texts(self, texts):
        raise TransientEmbeddingError("429 rate limited")


async def test_transient_embedding_error_is_retryable(client, engine) -> None:
    doc = await _upload(client, "flaky.md", b"# Title\nSome content")
    version = _version(engine, doc["id"])
    with pytest.raises(TransientIngestionError):
        run_ingestion(str(version.id), _deps(engine, Recorder(), FlakyEmbedder()))
    # a later attempt with a healthy embedder succeeds
    assert run_ingestion(str(version.id), _deps(engine, Recorder())) == "ready"


async def test_celery_task_retries_then_fails(client, engine, monkeypatch) -> None:
    """The Celery task retries transient errors (1 attempt + 3 retries) and then marks the version failed."""
    doc = await _upload(client, "gives-up.md", b"# T\nbody")
    version = _version(engine, doc["id"])
    recorder = Recorder()
    attempts = []

    class CountingFlaky(MockEmbedder):
        def embed_texts(self, texts):
            attempts.append(1)
            raise TransientEmbeddingError("429 rate limited")

    monkeypatch.setattr(ingestion, "default_deps", lambda: _deps(engine, recorder, CountingFlaky()))
    monkeypatch.setattr(ingestion.ingest_document_version, "default_retry_delay", 0)
    import time as _time

    monkeypatch.setattr(_time, "sleep", lambda *_: None)
    result = ingestion.ingest_document_version.apply(args=[str(version.id)])  # eager: retries run inline
    assert result.get(propagate=False) == "failed"
    assert len(attempts) == 1 + ingestion.MAX_RETRIES
    version = _version(engine, doc["id"])
    assert version.status == DocumentStatus.failed
    assert "Gave up after 3 retries" in version.error


async def test_dispatcher_housekeeping_purges_old_rows_and_fails_stuck_versions(client, engine) -> None:
    from datetime import UTC, datetime, timedelta

    from app.workers.dispatcher import fail_stuck_processing, purge_dispatched

    recent = await _upload(client, "recent.md", b"# Recent\nstill processing")
    stuck = await _upload(client, "stuck.md", b"# Stuck\nworker died")
    recent_v, stuck_v = _version(engine, recent["id"]), _version(engine, stuck["id"])
    long_ago = datetime.now(UTC) - timedelta(hours=3)
    with Session(engine) as session, session.begin():
        session.execute(
            sa.update(DocumentVersion)
            .where(DocumentVersion.id.in_([recent_v.id, stuck_v.id]))
            .values(status=DocumentStatus.processing, processing_started_at=datetime.now(UTC))
        )
        session.execute(
            sa.update(DocumentVersion).where(DocumentVersion.id == stuck_v.id).values(processing_started_at=long_ago)
        )
        session.execute(
            sa.update(OutboxEvent)
            .where(OutboxEvent.aggregate_id == stuck_v.id)
            .values(status=OutboxStatus.dispatched, dispatched_at=datetime.now(UTC) - timedelta(days=30))
        )
        session.execute(
            sa.update(OutboxEvent)
            .where(OutboxEvent.aggregate_id == recent_v.id)
            .values(status=OutboxStatus.dispatched, dispatched_at=datetime.now(UTC))
        )

    recorder = Recorder()
    assert fail_stuck_processing(engine, recorder) == 1
    assert _version(engine, stuck["id"]).status == DocumentStatus.failed
    assert "upload the file again" in _version(engine, stuck["id"]).error
    assert _version(engine, recent["id"]).status == DocumentStatus.processing
    assert recorder.statuses(stuck["id"]) == ["failed"] and recorder.statuses(recent["id"]) == []

    assert purge_dispatched(engine, retention_days=7) >= 1
    with Session(engine) as session:
        remaining = session.scalars(
            sa.select(OutboxEvent.aggregate_id).where(OutboxEvent.aggregate_id.in_([recent_v.id, stuck_v.id]))
        ).all()
    assert remaining == [recent_v.id]


async def test_run_ingestion_records_processing_start(client, engine) -> None:
    doc = await _upload(client, "timed.md", b"# Timed\nbody text")
    version = _version(engine, doc["id"])
    assert version.processing_started_at is None
    assert run_ingestion(str(version.id), _deps(engine, Recorder())) == "ready"
    assert _version(engine, doc["id"]).processing_started_at is not None


def test_redelivery_guard_gives_up_after_repeated_crashes(engine) -> None:
    from app.redis_client import make_sync_redis

    redis_client = make_sync_redis(get_settings().redis_url)
    deps = IngestionDeps(
        engine=engine,
        storage=S3Storage(get_settings()),
        embedder=MockEmbedder(),
        publish=lambda *_: None,
        redis=redis_client,
    )
    vid = str(uuid.uuid4())
    try:
        assert ingestion.redelivery_exhausted(deps, vid, redelivered=False) is False
        assert ingestion.redelivery_exhausted(deps, vid, redelivered=True) is False  # first redelivery: retry
        assert ingestion.redelivery_exhausted(deps, vid, redelivered=True) is False
        assert ingestion.redelivery_exhausted(deps, vid, redelivered=True) is True  # third: poisonous document
        assert redis_client.ttl(f"ingest:redelivered:{vid}") > 0
        no_redis = IngestionDeps(engine=engine, storage=deps.storage, embedder=deps.embedder, publish=deps.publish)
        assert ingestion.redelivery_exhausted(no_redis, vid, redelivered=True) is False
    finally:
        redis_client.delete(f"ingest:redelivered:{vid}")
        redis_client.close()
