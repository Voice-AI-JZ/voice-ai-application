from __future__ import annotations

import uuid
from urllib.parse import parse_qs, urlparse

import boto3
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.knowledge import Document, DocumentVersion, OutboxEvent
from app.services import documents as document_service
from app.services.storage import S3Storage
from tests.factories import create_business, create_receptionist, seeded_business_id, sync_engine
from tests.fixtures_files import MARKDOWN_FAQ, make_docx, make_pdf
from tests.helpers import auth, login, login_as

pytestmark = pytest.mark.usefixtures("seeded")


def _s3():
    return boto3.client("s3", region_name=get_settings().aws_region)


def _objects(prefix: str) -> list[dict]:
    resp = _s3().list_objects_v2(Bucket=get_settings().s3_bucket_name, Prefix=prefix)
    return resp.get("Contents", [])


def _db_counts() -> dict[str, int]:
    engine = sync_engine()
    with Session(engine) as session:
        out = {
            m.__tablename__: session.scalar(sa.select(sa.func.count()).select_from(m))
            for m in (Document, DocumentVersion, OutboxEvent)
        }
    engine.dispose()
    return out


async def _upload(client, token, filename, data, content_type="application/octet-stream"):
    return await client.post(
        "/api/business/documents", files={"file": (filename, data, content_type)}, headers=auth(token)
    )


@pytest.mark.parametrize(
    ("filename", "data_factory", "content_type"),
    [
        ("faq.md", lambda: MARKDOWN_FAQ.encode(), "text/markdown; charset=utf-8"),
        ("notes.txt", lambda: b"Opening hours: 8-18", "text/plain; charset=utf-8"),
        ("prices.pdf", lambda: make_pdf(["Price list", "Boiler service 149 EUR"]), "application/pdf"),
        (
            "policy.docx",
            lambda: make_docx([("Heading 1", "Policy"), ("Normal", "Cancellation is free up to 24 hours before.")]),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
    ],
)
async def test_upload_stores_object_and_rows_atomically(client, filename, data_factory, content_type) -> None:
    owner = await login(client, "business")
    business_id = seeded_business_id()
    data = data_factory()
    r = await _upload(client, owner, filename, data)
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["filename"] == filename
    assert doc["status"] == "uploaded"
    assert doc["size_bytes"] == len(data)
    assert doc["content_type"] == content_type

    engine = sync_engine()
    with Session(engine) as session:
        version = session.scalar(sa.select(DocumentVersion).where(DocumentVersion.document_id == uuid.UUID(doc["id"])))
        outbox = session.scalars(sa.select(OutboxEvent).where(OutboxEvent.aggregate_id == version.id)).all()
    engine.dispose()

    prefix = f"businesses/{business_id}/documents/{doc['id']}/v1/"
    assert version.s3_key.startswith(prefix)
    assert filename not in version.s3_key  # raw filenames never end up in keys
    head = _s3().head_object(Bucket=get_settings().s3_bucket_name, Key=version.s3_key)
    assert head["ServerSideEncryption"] == "AES256"
    assert head["Metadata"]["document-id"] == doc["id"]
    assert len(outbox) == 1
    assert outbox[0].event_type == "document.ingest"
    assert outbox[0].status.value == "pending"
    payload = dict(outbox[0].payload)
    assert payload.pop("trace")["traceparent"].startswith("00-")  # the dispatcher continues the upload's trace
    assert payload == {"document_id": doc["id"], "version_id": str(version.id), "version": 1}


@pytest.mark.parametrize(
    ("filename", "data", "status"),
    [
        ("evil.pdf", b"MZ\x90\x00binary", 415),
        ("image.png", b"\x89PNG\r\n", 415),
        ("too-big.txt", b"a" * (10 * 1024 * 1024 + 1), 413),
    ],
)
async def test_rejected_uploads_write_nothing(client, filename, data, status) -> None:
    owner = await login(client, "business")
    business_id = seeded_business_id()
    before_db, before_s3 = _db_counts(), len(_objects(f"businesses/{business_id}/"))
    r = await _upload(client, owner, filename, data)
    assert r.status_code == status, r.text
    assert _db_counts() == before_db
    assert len(_objects(f"businesses/{business_id}/")) == before_s3


class _FailingSession:
    """Simulates the database failing after the S3 object was written."""

    def add(self, _obj) -> None:
        pass

    async def flush(self) -> None:
        raise RuntimeError("database unavailable")

    async def rollback(self) -> None:
        pass


async def test_db_failure_removes_s3_object(app) -> None:
    business_id = uuid.uuid4()
    storage = S3Storage(get_settings())
    with pytest.raises(RuntimeError):
        await document_service.upload_document(
            _FailingSession(),  # type: ignore[arg-type]
            storage,
            business_id=business_id,
            uploaded_by=uuid.uuid4(),
            filename="faq.md",
            data=MARKDOWN_FAQ.encode(),
        )
    assert _objects(f"businesses/{business_id}/") == []


async def test_list_and_download(client) -> None:
    owner = await login(client, "business")
    first = (await _upload(client, owner, "first.txt", b"first document")).json()
    second = (await _upload(client, owner, "Preise 2026.md", b"# Preise\nHeizung")).json()

    listed = (await client.get("/api/business/documents", headers=auth(owner))).json()
    ids = [d["id"] for d in listed]
    assert ids.index(second["id"]) < ids.index(first["id"])  # newest first

    r = await client.get(f"/api/business/documents/{second['id']}/download", headers=auth(owner))
    assert r.status_code == 200
    body = r.json()
    assert body["expires_in"] == 300
    query = parse_qs(urlparse(body["url"]).query)
    assert query["response-content-disposition"] == ['attachment; filename="Preise 2026.md"']

    # the URL points at the stored object, which holds the original bytes
    engine = sync_engine()
    with Session(engine) as session:
        key = session.scalar(
            sa.select(DocumentVersion.s3_key).where(DocumentVersion.document_id == uuid.UUID(second["id"]))
        )
    engine.dispose()
    assert key in urlparse(body["url"]).path
    obj = _s3().get_object(Bucket=get_settings().s3_bucket_name, Key=key)
    assert obj["Body"].read() == b"# Preise\nHeizung"


async def test_tenant_isolation_and_receptionist_access(client) -> None:
    owner = await login(client, "business")
    doc = (await _upload(client, owner, "private.txt", b"internal pricing")).json()
    business_id = seeded_business_id()

    other = create_business()
    other_token = await login_as(client, other["email"], other["password"], "business")
    assert doc["id"] not in [
        d["id"] for d in (await client.get("/api/business/documents", headers=auth(other_token))).json()
    ]
    r = await client.get(f"/api/business/documents/{doc['id']}/download", headers=auth(other_token))
    assert r.status_code == 404

    anna = await login(client, "receptionist")
    base = f"/api/receptionist/businesses/{business_id}/documents"
    assert doc["id"] in [d["id"] for d in (await client.get(base, headers=auth(anna))).json()]
    assert (await client.get(f"{base}/{doc['id']}/download", headers=auth(anna))).status_code == 200

    outsider = create_receptionist(["en"])
    outsider_token = await login_as(client, outsider["email"], outsider["password"], "receptionist")
    assert (await client.get(base, headers=auth(outsider_token))).status_code == 403
    assert (await client.get(f"{base}/{doc['id']}/download", headers=auth(outsider_token))).status_code == 403


async def _ingest(engine, document_id: str) -> str:
    from app.rag.embeddings import MockEmbedder
    from app.workers.ingestion import IngestionDeps, run_ingestion

    with Session(engine) as session:
        version_id = session.scalar(
            sa.select(DocumentVersion.id).where(DocumentVersion.document_id == uuid.UUID(document_id))
        )
    deps = IngestionDeps(
        engine=engine, storage=S3Storage(get_settings()), embedder=MockEmbedder(), publish=lambda *_: None
    )
    assert run_ingestion(str(version_id), deps) == "ready"
    return str(version_id)


async def test_delete_removes_rows_immediately_and_purges_s3_through_the_outbox(client, app) -> None:
    import asyncio
    import json

    from app.models.chunks import DocumentChunk
    from app.realtime.channels import business_channel
    from app.services.documents import PURGE_EVENT
    from app.workers.dispatcher import dispatch_once

    owner = await login(client, "business")
    doc = (await _upload(client, owner, "to-delete.md", MARKDOWN_FAQ.encode())).json()
    engine = sync_engine()
    version_id = await _ingest(engine, doc["id"])
    with Session(engine) as session:
        key = session.scalar(sa.select(DocumentVersion.s3_key).where(DocumentVersion.id == uuid.UUID(version_id)))
        assert (
            session.scalar(
                sa.select(sa.func.count())
                .select_from(DocumentChunk)
                .where(DocumentChunk.document_id == uuid.UUID(doc["id"]))
            )
            > 0
        )
    assert _objects(key)

    pubsub = app.state.redis.pubsub()
    await pubsub.subscribe(business_channel(seeded_business_id()))
    try:
        r = await client.delete(f"/api/business/documents/{doc['id']}", headers=auth(owner))
        assert r.status_code == 204
        for _ in range(40):
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
            if message:
                break
        assert message and json.loads(message["data"])["type"] == "document.deleted"
        assert json.loads(message["data"])["document_id"] == doc["id"]
    finally:
        await pubsub.aclose()

    # Database: gone at once (document, version, chunks); the file purge waits in the outbox.
    assert doc["id"] not in {d["id"] for d in (await client.get("/api/business/documents", headers=auth(owner))).json()}
    with Session(engine) as session:
        assert session.get(Document, uuid.UUID(doc["id"])) is None
        assert session.get(DocumentVersion, uuid.UUID(version_id)) is None
        assert (
            session.scalar(
                sa.select(sa.func.count())
                .select_from(DocumentChunk)
                .where(DocumentChunk.document_id == uuid.UUID(doc["id"]))
            )
            == 0
        )
        purge = session.scalar(
            sa.select(OutboxEvent).where(
                OutboxEvent.aggregate_id == uuid.UUID(doc["id"]), OutboxEvent.event_type == PURGE_EVENT
            )
        )
    assert purge is not None and purge.payload["s3_keys"] == [key]
    assert _objects(key)  # not yet
    assert (await client.delete(f"/api/business/documents/{doc['id']}", headers=auth(owner))).status_code == 404

    # Dispatcher: a failing S3 keeps the row and backs off; a working S3 deletes the file and marks it dispatched.
    def broken(_keys):
        raise ConnectionError("s3 down")

    dispatch_once(engine, lambda _v: None, lambda *_: None, purge=broken)  # other pending rows may succeed
    with Session(engine) as session:
        row = session.get(OutboxEvent, purge.id)
        assert row.status.value == "pending" and row.attempts == 1 and "s3 down" in row.last_error
        row.available_at = sa.func.now()
        session.commit()
    storage = S3Storage(get_settings())
    assert dispatch_once(engine, lambda _v: None, lambda *_: None, purge=storage.delete_objects) >= 1
    assert _objects(key) == []
    with Session(engine) as session:
        assert session.get(OutboxEvent, purge.id).status.value == "dispatched"
    engine.dispose()
    await asyncio.sleep(0)


async def test_delete_is_tenant_scoped_and_owner_only(client) -> None:
    owner = await login(client, "business")
    doc = (await _upload(client, owner, "mine.md", b"# Mine\nprivate")).json()
    other = create_business()
    other_owner = await login_as(client, other["email"], other["password"], "business")
    assert (await client.delete(f"/api/business/documents/{doc['id']}", headers=auth(other_owner))).status_code == 404
    receptionist = await login(client, "receptionist")
    r = await client.delete(
        f"/api/receptionist/businesses/{seeded_business_id()}/documents/{doc['id']}", headers=auth(receptionist)
    )
    assert r.status_code in (404, 405)  # no such route for receptionists
    assert (await client.delete(f"/api/business/documents/{doc['id']}", headers=auth(receptionist))).status_code == 403
    assert (await client.delete(f"/api/business/documents/{doc['id']}", headers=auth(owner))).status_code == 204


async def test_ingestion_of_a_deleted_version_stops_quietly(client) -> None:
    from app.rag.embeddings import MockEmbedder
    from app.workers.ingestion import IngestionDeps, run_ingestion

    owner = await login(client, "business")
    doc = (await _upload(client, owner, "racing.md", b"# Racing\nbeing processed")).json()
    engine = sync_engine()
    with Session(engine) as session:
        version_id = session.scalar(
            sa.select(DocumentVersion.id).where(DocumentVersion.document_id == uuid.UUID(doc["id"]))
        )
    assert (await client.delete(f"/api/business/documents/{doc['id']}", headers=auth(owner))).status_code == 204
    deps = IngestionDeps(
        engine=engine, storage=S3Storage(get_settings()), embedder=MockEmbedder(), publish=lambda *_: None
    )
    assert run_ingestion(str(version_id), deps) == "missing"
    engine.dispose()
