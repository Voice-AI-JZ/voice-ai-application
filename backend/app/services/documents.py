"""Knowledge-base document upload: validation, S3 storage and the transactional outbox."""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import re
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime

from opentelemetry import trace
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import DomainError, NotFound
from app.models.knowledge import Document, DocumentStatus, DocumentVersion, OutboxEvent
from app.realtime.channels import publish_business_event
from app.services.storage import S3Storage
from app.telemetry import metrics as tm
from app.telemetry.context import with_trace

logger = logging.getLogger(__name__)
tracer = trace.get_tracer("voiceai.documents")

INGEST_EVENT = "document.ingest"
PURGE_EVENT = "document.purge_s3"  # payload: {"document_id", "business_id", "s3_keys": [...]}


@dataclass(frozen=True)
class FileKind:
    name: str
    content_type: str
    extensions: tuple[str, ...]


KINDS = {
    "pdf": FileKind("pdf", "application/pdf", (".pdf",)),
    "docx": FileKind("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", (".docx",)),
    "txt": FileKind("txt", "text/plain; charset=utf-8", (".txt",)),
    "md": FileKind("md", "text/markdown; charset=utf-8", (".md", ".markdown")),
}

ALLOWED_EXTENSIONS = {ext: kind for kind in KINDS.values() for ext in kind.extensions}


class UnsupportedFile(DomainError):
    def __init__(self, detail: str = "Unsupported file type. Upload a PDF, DOCX, TXT or Markdown file."):
        super().__init__(415, detail)


class FileTooLarge(DomainError):
    def __init__(self, limit_mb: int):
        super().__init__(413, f"File is larger than {limit_mb} MB")


def extension_of(filename: str) -> str:
    match = re.search(r"(\.[A-Za-z0-9]+)$", filename or "")
    return match.group(1).lower() if match else ""


def sniff_kind(filename: str, data: bytes) -> FileKind:
    """Trust neither the extension nor the browser's content type alone: both must agree with the bytes."""
    kind = ALLOWED_EXTENSIONS.get(extension_of(filename))
    if kind is None or not data:
        raise UnsupportedFile()
    if kind.name == "pdf":
        if not data.startswith(b"%PDF-"):
            raise UnsupportedFile("The file content is not a PDF")
    elif kind.name == "docx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                if "word/document.xml" not in zf.namelist():
                    raise UnsupportedFile("The file content is not a Word document")
        except zipfile.BadZipFile:
            raise UnsupportedFile("The file content is not a Word document") from None
    else:
        if b"\x00" in data:
            raise UnsupportedFile("Text files must not contain binary data")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise UnsupportedFile("Text files must be UTF-8 encoded") from None
    return kind


def sanitize_filename(filename: str) -> str:
    """Display-safe name: no paths, control characters or quotes; length-limited; keeps the extension."""
    name = (filename or "document").replace("\\", "/").split("/")[-1]
    name = unicodedata.normalize("NFC", name)
    name = "".join(ch for ch in name if ch.isprintable() and ch not in '<>:"|?*')
    name = re.sub(r"\s+", " ", name).strip(" .") or "document"
    if len(name) > 200:
        ext = extension_of(name)
        name = name[: 200 - len(ext)] + ext
    return name


def object_key(storage: S3Storage, business_id: uuid.UUID, document_id: uuid.UUID, version: int, ext: str) -> str:
    return storage.key(f"businesses/{business_id}/documents/{document_id}/v{version}/{uuid.uuid4().hex}{ext}")


class DocumentOut(BaseModel):
    id: str
    filename: str
    content_type: str
    size_bytes: int
    status: DocumentStatus
    version: int
    chunk_count: int
    error: str | None
    created_at: datetime


def _out(document: Document, version: DocumentVersion) -> DocumentOut:
    return DocumentOut(
        id=str(document.id),
        filename=document.filename,
        content_type=document.content_type,
        size_bytes=version.size_bytes,
        status=version.status,
        version=version.version,
        chunk_count=version.chunk_count,
        error=version.error,
        created_at=document.created_at,
    )


async def upload_document(
    session: AsyncSession,
    storage: S3Storage,
    *,
    business_id: uuid.UUID,
    uploaded_by: uuid.UUID,
    filename: str,
    data: bytes,
) -> DocumentOut:
    try:
        kind = sniff_kind(filename, data)
    except UnsupportedFile:
        tm.document_uploads.add(1, {"outcome": "rejected_type"})
        raise
    display_name = sanitize_filename(filename)
    document_id = uuid.uuid4()
    key = object_key(storage, business_id, document_id, 1, kind.extensions[0])
    with tracer.start_as_current_span(
        "document.upload",
        attributes={
            "document_id": str(document_id),
            "business_id": str(business_id),
            "document.kind": kind.name,
            "document.size_bytes": len(data),
        },
    ) as span:
        out = await _store_upload(
            session, storage, business_id, uploaded_by, document_id, display_name, key, kind, data
        )
        span.set_attribute("version_id", out.version_id)
        return out.document


async def _store_upload(session, storage, business_id, uploaded_by, document_id, display_name, key, kind, data):
    # 1) S3 first: the object must exist before anything references it.
    try:
        await asyncio.to_thread(
            storage.put_object,
            key,
            data,
            kind.content_type,
            {"business-id": str(business_id), "document-id": str(document_id)},
        )
    except Exception:
        tm.document_uploads.add(1, {"outcome": "storage_failed"})
        raise

    # 2) One DB transaction for the document, its version and the outbox event (S3 cannot join this transaction).
    try:
        document = Document(
            id=document_id,
            business_id=business_id,
            filename=display_name,
            content_type=kind.content_type,
            current_version=1,
            uploaded_by=uploaded_by,
        )
        version = DocumentVersion(
            document_id=document_id,
            version=1,
            s3_key=key,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            status=DocumentStatus.uploaded,
        )
        session.add(document)
        session.add(version)
        await session.flush()
        session.add(
            OutboxEvent(
                event_type=INGEST_EVENT,
                aggregate_id=version.id,
                # The trace context rides along so the dispatcher and the ingestion worker continue this trace.
                payload=with_trace({"document_id": str(document_id), "version_id": str(version.id), "version": 1}),
            )
        )
        await session.commit()
    except Exception:
        tm.document_uploads.add(1, {"outcome": "database_failed"})
        await session.rollback()
        # 3) Compensate: never leave an orphaned object behind.
        try:
            await asyncio.to_thread(storage.delete_object, key)
        except Exception:  # pragma: no cover - logged for manual cleanup
            logger.exception("Failed to delete orphaned S3 object %s", key)
        raise
    tm.document_uploads.add(1, {"outcome": "stored"})
    await session.refresh(document)
    return _StoredUpload(document=_out(document, version), version_id=str(version.id))


@dataclass
class _StoredUpload:
    document: DocumentOut
    version_id: str


async def delete_document(session: AsyncSession, redis, *, business_id: uuid.UUID, document_id: uuid.UUID) -> dict:
    """Remove a document everywhere, in a safe order.

    1) One Postgres transaction deletes the document (versions and chunks go with it through the FK cascades, so the
       retrieval pipeline stops seeing it immediately) and writes an outbox event listing the S3 keys.
    2) The dispatcher deletes the S3 objects from that event with retries and backoff, so a failed or interrupted
       S3 call can never leave orphaned files; nothing in the database references them any more.
    An ingestion task still running for one of these versions finds no row to update and stops.
    """
    with tracer.start_as_current_span(
        "document.delete", attributes={"document_id": str(document_id), "business_id": str(business_id)}
    ):
        return await _delete_document(session, redis, business_id=business_id, document_id=document_id)


async def _delete_document(session: AsyncSession, redis, *, business_id: uuid.UUID, document_id: uuid.UUID) -> dict:
    document = await session.scalar(
        select(Document).where(Document.id == document_id, Document.business_id == business_id).with_for_update()
    )
    if document is None:
        raise NotFound("Document not found")
    keys = list(await session.scalars(select(DocumentVersion.s3_key).where(DocumentVersion.document_id == document_id)))
    filename = document.filename
    trace.get_current_span().set_attribute("document.versions", len(keys))
    session.add(
        OutboxEvent(
            event_type=PURGE_EVENT,
            aggregate_id=document_id,
            payload=with_trace({"document_id": str(document_id), "business_id": str(business_id), "s3_keys": keys}),
        )
    )
    await session.execute(delete(Document).where(Document.id == document_id))
    await session.commit()
    tm.documents_deleted.add(1)

    event = {
        "type": "document.deleted",
        "business_id": str(business_id),
        "document_id": str(document_id),
        "filename": filename,
    }
    try:
        await publish_business_event(redis, str(business_id), event)
    except Exception:  # the deletion is done; a missed live update only costs a page refresh
        logger.exception("Could not publish document.deleted for %s", document_id)
    return event


async def list_documents(session: AsyncSession, business_id: uuid.UUID) -> list[DocumentOut]:
    rows = await session.execute(
        select(Document, DocumentVersion)
        .join(
            DocumentVersion,
            (DocumentVersion.document_id == Document.id) & (DocumentVersion.version == Document.current_version),
        )
        .where(Document.business_id == business_id)
        .order_by(Document.created_at.desc())
    )
    return [_out(d, v) for d, v in rows]


async def download_url(
    session: AsyncSession, storage: S3Storage, business_id: uuid.UUID, document_id: uuid.UUID, expires_in: int = 300
) -> dict:
    row = (
        await session.execute(
            select(Document, DocumentVersion)
            .join(
                DocumentVersion,
                (DocumentVersion.document_id == Document.id) & (DocumentVersion.version == Document.current_version),
            )
            .where(Document.id == document_id, Document.business_id == business_id)
        )
    ).first()
    if row is None:
        raise NotFound("Document not found")
    document, version = row
    url = await asyncio.to_thread(
        storage.presigned_download_url, version.s3_key, document.filename, document.content_type, expires_in
    )
    return {"url": url, "expires_in": expires_in, "filename": document.filename}
