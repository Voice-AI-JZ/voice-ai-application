"""Hybrid RAG with real OpenAI embeddings and a real gpt-5-nano answer. `uv run pytest tests/live/test_rag_live.py -m live -s`."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import Session

from app.config import get_settings
from app.llm.provider import OpenAILLM
from app.models.chunks import DocumentChunk
from app.models.knowledge import Document, DocumentStatus, DocumentVersion
from app.rag.chunking import chunk_sections
from app.rag.embeddings import OpenAIEmbedder
from app.rag.extract import extract_markdown
from app.rag.retrieval import NOT_FOUND_ANSWER, search
from tests.factories import create_business, sync_engine
from tests.rag_corpus import DOCUMENTS, LABELLED_QUESTIONS

pytestmark = [pytest.mark.live, pytest.mark.usefixtures("seeded")]


def _ingest_real(business_id: uuid.UUID, embedder: OpenAIEmbedder) -> None:
    engine = sync_engine()
    with Session(engine) as session, session.begin():
        for filename, text in DOCUMENTS.items():
            doc = Document(business_id=business_id, filename=filename, content_type="text/markdown; charset=utf-8")
            session.add(doc)
            session.flush()
            version = DocumentVersion(
                document_id=doc.id,
                version=1,
                s3_key="live",
                size_bytes=len(text),
                sha256="0" * 64,
                status=DocumentStatus.ready,
                embedding_model=embedder.model_name,
                processed_at=datetime.now(UTC),
            )
            session.add(version)
            session.flush()
            chunks = chunk_sections(filename, extract_markdown(text))
            vectors = embedder.embed_texts([c.content for c in chunks])
            for chunk, vector in zip(chunks, vectors, strict=True):
                session.add(
                    DocumentChunk(
                        document_version_id=version.id,
                        document_id=doc.id,
                        business_id=business_id,
                        chunk_index=chunk.index,
                        heading=chunk.heading,
                        content=chunk.content,
                        token_count=chunk.token_count,
                        embedding=vector,
                        embedding_model=embedder.model_name,
                    )
                )
            version.chunk_count = len(chunks)
            doc.active_version_id = version.id
    engine.dispose()


async def test_real_embeddings_and_grounded_answer(app) -> None:
    settings = get_settings()
    embedder, llm = OpenAIEmbedder(settings), OpenAILLM(settings)
    business_id = uuid.UUID(create_business(["en", "de"])["business_id"])
    _ingest_real(business_id, embedder)

    hits = []
    async with app.state.sessionmaker() as session:
        for question, expected in LABELLED_QUESTIONS:
            result = await search(session, embedder, llm, business_id, question, top_k=3)
            hit = any(expected in (p.heading or "") for p in result.passages)
            hits.append(hit)
            print(f"{'HIT ' if hit else 'MISS'} {question!r} -> {[p.heading for p in result.passages]}")
        answered = await search(
            session, embedder, llm, business_id, "How much is the emergency call-out at night?", answer=True
        )
        unanswerable = await search(session, embedder, llm, business_id, "Do you sell used cars?", answer=True)
    print("answer:", answered.answer)
    print("unanswerable:", unanswerable.answer)
    assert sum(hits) >= 9, hits
    assert "129" in answered.answer
    assert "[" in answered.answer and "]" in answered.answer  # cites passages
    assert unanswerable.answer.strip().strip('"') == NOT_FOUND_ANSWER
