"""Hybrid retrieval quality and scoping on a labelled corpus (mock embeddings; see tests/live for real ones)."""

from __future__ import annotations

import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.config import get_settings
from app.llm.provider import MockLLM
from app.models.chunks import DocumentChunk
from app.models.knowledge import Document, DocumentStatus, DocumentVersion
from app.rag.embeddings import MockEmbedder
from app.rag.retrieval import NOT_FOUND_ANSWER, rrf_fuse, search
from app.services.storage import S3Storage
from app.workers.ingestion import IngestionDeps, run_ingestion
from tests.factories import create_business, create_receptionist, seeded_business_id, sync_engine
from tests.helpers import auth, login, login_as
from tests.rag_corpus import DOCUMENTS, LABELLED_QUESTIONS, OTHER_BUSINESS_DOC

pytestmark = pytest.mark.usefixtures("seeded")


async def _ingest(client, token: str, filename: str, text: str) -> str:
    r = await client.post("/api/business/documents", files={"file": (filename, text.encode())}, headers=auth(token))
    assert r.status_code == 201, r.text
    engine = sync_engine()
    with Session(engine) as session:
        version_id = session.scalar(
            sa.select(DocumentVersion.id).where(DocumentVersion.document_id == uuid.UUID(r.json()["id"]))
        )
    deps = IngestionDeps(
        engine=engine, storage=S3Storage(get_settings()), embedder=MockEmbedder(), publish=lambda *_: None
    )
    assert run_ingestion(str(version_id), deps) == "ready"
    engine.dispose()
    return r.json()["id"]


@pytest.fixture(scope="module")
async def corpus(client_module):
    client = client_module
    business = create_business(["en", "de"])
    token = await login_as(client, business["email"], business["password"], "business")
    for filename, text in DOCUMENTS.items():
        await _ingest(client, token, filename, text)
    # Same keywords in another business's knowledge base: must never leak into results.
    mueller = await login(client, "business")
    await _ingest(client, mueller, "other-company.md", OTHER_BUSINESS_DOC)
    business["token"] = token
    return business


@pytest.fixture(scope="module")
async def client_module(app):
    import httpx

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        yield c


def test_rrf_math() -> None:
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    fused = rrf_fuse({"vector": [a, b], "keyword": [b, c]})
    assert fused[b][0] == pytest.approx(1 / 62 + 1 / 61)
    assert fused[a][0] == pytest.approx(1 / 61)
    assert fused[b][1] == ["vector", "keyword"]
    assert max(fused, key=lambda k: fused[k][0]) == b


async def test_labelled_questions_top3(app, corpus) -> None:
    hits = []
    async with app.state.sessionmaker() as session:
        for question, expected in LABELLED_QUESTIONS:
            result = await search(
                session, MockEmbedder(), MockLLM(), uuid.UUID(corpus["business_id"]), question, top_k=3
            )
            hits.append(any(expected in (p.heading or "") for p in result.passages))
    assert sum(hits) >= 9, list(zip([q for q, _ in LABELLED_QUESTIONS], hits, strict=True))


async def test_results_scoped_to_business(app, corpus) -> None:
    async with app.state.sessionmaker() as session:
        result = await search(
            session,
            MockEmbedder(),
            MockLLM(),
            uuid.UUID(corpus["business_id"]),
            "emergency call-out fee boiler service warranty",
            top_k=10,
        )
    assert result.passages
    assert all(p.filename != "other-company.md" for p in result.passages)


async def test_keyword_only_term_is_found_and_sources_reported(app, corpus) -> None:
    async with app.state.sessionmaker() as session:
        result = await search(session, MockEmbedder(), MockLLM(), uuid.UUID(corpus["business_id"]), "WP-2040", top_k=3)
    top = result.passages[0]
    assert "WP-2040" in top.content
    assert "keyword" in top.sources


async def test_inactive_versions_and_other_models_excluded(app, corpus) -> None:
    engine = sync_engine()
    with Session(engine) as session, session.begin():
        doc = Document(business_id=uuid.UUID(corpus["business_id"]), filename="draft.md", content_type="text/markdown")
        session.add(doc)
        session.flush()
        version = DocumentVersion(
            document_id=doc.id, version=1, s3_key="x", size_bytes=1, sha256="0" * 64, status=DocumentStatus.processing
        )
        session.add(version)
        session.flush()
        vec = MockEmbedder().embed_texts(["secret draft price list zebra"])[0]
        session.add(
            DocumentChunk(
                document_version_id=version.id,
                document_id=doc.id,
                business_id=uuid.UUID(corpus["business_id"]),
                chunk_index=0,
                content="secret draft price list zebra",
                token_count=5,
                embedding=vec,
                embedding_model="mock-hash-embedding-v1",
            )
        )
        # a ready+active document but embedded with a different model
        doc2 = Document(
            business_id=uuid.UUID(corpus["business_id"]), filename="old-model.md", content_type="text/markdown"
        )
        session.add(doc2)
        session.flush()
        v2 = DocumentVersion(
            document_id=doc2.id, version=1, s3_key="y", size_bytes=1, sha256="0" * 64, status=DocumentStatus.ready
        )
        session.add(v2)
        session.flush()
        doc2.active_version_id = v2.id
        session.add(
            DocumentChunk(
                document_version_id=v2.id,
                document_id=doc2.id,
                business_id=uuid.UUID(corpus["business_id"]),
                chunk_index=0,
                content="zebra crossing",
                token_count=2,
                embedding=vec,
                embedding_model="some-other-model",
            )
        )
    engine.dispose()
    async with app.state.sessionmaker() as session:
        result = await search(session, MockEmbedder(), MockLLM(), uuid.UUID(corpus["business_id"]), "zebra", top_k=10)
    assert all(p.filename not in ("draft.md", "old-model.md") for p in result.passages)


async def test_answer_with_citation_and_not_found(app, corpus) -> None:
    async with app.state.sessionmaker() as session:
        found = await search(
            session,
            MockEmbedder(),
            MockLLM(),
            uuid.UUID(corpus["business_id"]),
            "How much does a boiler service cost?",
            answer=True,
        )
        missing = await search(
            session, MockEmbedder(), MockLLM(), uuid.UUID(corpus["business_id"]), "Do you sell used cars?", answer=True
        )
    assert "149 EUR" in found.answer
    assert "[1]" in found.answer or "[2]" in found.answer or "[3]" in found.answer
    assert missing.answer == NOT_FOUND_ANSWER


async def test_search_endpoints_authorization(client_module, corpus) -> None:
    client = client_module
    business_id = seeded_business_id()
    anna = await login(client, "receptionist")
    r = await client.post(
        f"/api/receptionist/businesses/{business_id}/knowledge/search",
        json={"query": "emergency fee", "answer": True},
        headers=auth(anna),
    )
    assert r.status_code == 200, r.text
    assert "passages" in r.json()

    outsider = create_receptionist(["en"])
    token = await login_as(client, outsider["email"], outsider["password"], "receptionist")
    r = await client.post(
        f"/api/receptionist/businesses/{business_id}/knowledge/search",
        json={"query": "emergency fee"},
        headers=auth(token),
    )
    assert r.status_code == 403

    r = await client.post(
        "/api/business/knowledge/search", json={"query": "boiler service"}, headers=auth(corpus["token"])
    )
    assert r.status_code == 200
    assert all(p["filename"] != "other-company.md" for p in r.json()["passages"])

    r = await client.post(f"/internal/businesses/{corpus['business_id']}/knowledge/search", json={"query": "boiler"})
    assert r.status_code == 401
    r = await client.post(
        f"/internal/businesses/{corpus['business_id']}/knowledge/search",
        json={"query": "boiler"},
        headers={"X-Internal-Token": "test-internal-token"},
    )
    assert r.status_code == 200

    r = await client.post("/api/business/knowledge/search", json={"query": "x"}, headers=auth(corpus["token"]))
    assert r.status_code == 422


async def test_keyword_search_runs_while_the_embedding_is_fetched(app, corpus, monkeypatch) -> None:
    """Hybrid retrieval overlaps the two retrievers: the keyword query must start before the embedding call returns,
    and the fused result must be identical to the sequential one."""
    import asyncio
    import time

    from app.rag import retrieval

    marks: dict[str, float] = {}

    class SlowEmbedder(MockEmbedder):
        async def aembed_texts(self, texts):
            await asyncio.sleep(0.4)
            marks["embedded"] = time.monotonic()
            return self.embed_texts(texts)

    original_keyword = retrieval._keyword

    async def timed_keyword(*args, **kwargs):
        marks["keyword_started"] = time.monotonic()
        return await original_keyword(*args, **kwargs)

    monkeypatch.setattr(retrieval, "_keyword", timed_keyword)
    question = "How much is the emergency call-out fee?"
    async with app.state.sessionmaker() as session:
        started = time.monotonic()
        concurrent = await search(
            session, SlowEmbedder(), MockLLM(), uuid.UUID(corpus["business_id"]), question, top_k=3
        )
        elapsed = time.monotonic() - started
    assert marks["keyword_started"] < marks["embedded"]
    assert elapsed < 0.4 + 1.0  # not embed + keyword + vector in sequence on a slow machine, just a sanity bound
    async with app.state.sessionmaker() as session:
        sequential = await search(
            session, MockEmbedder(), MockLLM(), uuid.UUID(corpus["business_id"]), question, top_k=3
        )
    assert [p.chunk_id for p in concurrent.passages] == [p.chunk_id for p in sequential.passages]
