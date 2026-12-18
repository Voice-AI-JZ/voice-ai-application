"""Hybrid retrieval: pgvector semantic search + Postgres full-text search, fused with Reciprocal Rank Fusion,
optionally reranked by the LLM, optionally answered with citations. Always scoped to one business and to the active,
ready version of each document embedded with the configured model.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from dataclasses import dataclass, field

from opentelemetry import trace
from pydantic import BaseModel
from sqlalchemy import and_, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.llm.provider import LLM, LLMError, is_mock, word_overlap
from app.models.chunks import DocumentChunk
from app.models.knowledge import Document, DocumentStatus, DocumentVersion
from app.rag.embeddings import Embedder
from app.telemetry import metrics as tm

logger = logging.getLogger(__name__)
# Spans carry counts and timings only: the query text and the passages are the caller's data and stay out.
tracer = trace.get_tracer("voiceai.rag")

CANDIDATES_PER_RETRIEVER = 20
RRF_K = 60
NOT_FOUND_ANSWER = "I could not find this in the business documents."


class Passage(BaseModel):
    chunk_id: str
    document_id: str
    filename: str
    heading: str | None
    page: int | None
    content: str
    score: float
    sources: list[str]


class SearchResult(BaseModel):
    query: str
    passages: list[Passage]
    answer: str | None = None


@dataclass
class _Candidate:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    heading: str | None
    page: int | None
    content: str
    score: float = 0.0
    sources: list[str] = field(default_factory=list)


def rrf_fuse(rankings: dict[str, list[uuid.UUID]], k: int = RRF_K) -> dict[uuid.UUID, tuple[float, list[str]]]:
    """score(d) = Σ_r 1 / (k + rank_r(d)), rank starting at 1. Returns id → (score, retrievers that found it)."""
    fused: dict[uuid.UUID, tuple[float, list[str]]] = {}
    for source, ids in rankings.items():
        for rank, chunk_id in enumerate(ids, start=1):
            score, sources = fused.get(chunk_id, (0.0, []))
            fused[chunk_id] = (score + 1.0 / (k + rank), [*sources, source])
    return fused


def _eligible(business_id: uuid.UUID, embedding_model: str):
    return and_(
        DocumentChunk.business_id == business_id,
        DocumentChunk.embedding_model == embedding_model,
        Document.active_version_id == DocumentChunk.document_version_id,
        DocumentVersion.status == DocumentStatus.ready,
    )


def _base_query(*columns):
    return (
        select(*columns)
        .join(Document, Document.id == DocumentChunk.document_id)
        .join(DocumentVersion, DocumentVersion.id == DocumentChunk.document_version_id)
    )


async def _semantic(session: AsyncSession, business_id, model: str, query_vector: list[float]) -> list[uuid.UUID]:
    distance = DocumentChunk.embedding.cosine_distance(query_vector)
    rows = await session.scalars(
        _base_query(DocumentChunk.id)
        .where(_eligible(business_id, model))
        .order_by(distance)
        .limit(CANDIDATES_PER_RETRIEVER)
    )
    return list(rows)


def _keyword_query(text: str) -> str:
    """OR the meaningful words so partial matches still rank (websearch syntax treats spaces as AND)."""
    words = [w for w in re.findall(r"[\w-]+", text) if len(w) > 2 or any(ch.isdigit() for ch in w)]
    return " OR ".join(words[:24])


async def _keyword(session: AsyncSession, business_id, model: str, text: str) -> list[uuid.UUID]:
    query_text = _keyword_query(text)
    if not query_text:
        return []
    tsquery = func.websearch_to_tsquery(literal_column("'simple'::regconfig"), query_text)
    rank = func.ts_rank_cd(DocumentChunk.tsv, tsquery)
    rows = await session.scalars(
        _base_query(DocumentChunk.id)
        .where(_eligible(business_id, model), DocumentChunk.tsv.op("@@")(tsquery))
        .order_by(rank.desc())
        .limit(CANDIDATES_PER_RETRIEVER)
    )
    return list(rows)


async def _retrieve_concurrently(
    session: AsyncSession, embedder: Embedder, business_id, model: str, query: str
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    """Run the two retrievers at the same time. The keyword search needs no embedding, so it runs on the caller's
    session while the embedding API call and the vector search run on a second session from the same engine (one
    AsyncSession cannot execute two statements at once). The overall latency is max(embed + vector, keyword)
    instead of their sum, which matters most for the voice agent.

    If one of them fails, the other is awaited before the error is raised: the keyword query is using the caller's
    session, and a session closed under a running query loses its connection and hides the original error."""

    async def semantic() -> list[uuid.UUID]:
        with tracer.start_as_current_span("rag.embed_query", attributes={"embedding.model": model}):
            query_vector = (await embedder.aembed_texts([query]))[0]
        with tracer.start_as_current_span("rag.vector_search") as span:
            if session.bind is None:  # bound through a binds map: fall back to the shared session, sequentially
                ids = await _semantic(session, business_id, model, query_vector)
            else:
                async with AsyncSession(session.bind, expire_on_commit=False) as other:
                    ids = await _semantic(other, business_id, model, query_vector)
            span.set_attribute("rag.candidates", len(ids))
            return ids

    async def keyword() -> list[uuid.UUID]:
        with tracer.start_as_current_span("rag.keyword_search") as span:
            ids = await _keyword(session, business_id, model, query)
            span.set_attribute("rag.candidates", len(ids))
            return ids

    if session.bind is None:
        return await semantic(), await keyword()
    results = await asyncio.gather(semantic(), keyword(), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return tuple(results)


async def _load(session: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, _Candidate]:
    if not ids:
        return {}
    rows = await session.execute(
        select(
            DocumentChunk.id,
            DocumentChunk.document_id,
            Document.filename,
            DocumentChunk.heading,
            DocumentChunk.page,
            DocumentChunk.content,
        )
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(DocumentChunk.id.in_(ids))
    )
    return {r[0]: _Candidate(*r) for r in rows}


RERANK_SYSTEM = (
    "You rate how well passages answer a caller's question for a small business. "
    'Return JSON: {"scores": [{"id": <passage number>, "score": <0-10>}]}. 10 = directly answers.'
)


async def _rerank(llm: LLM, query: str, candidates: list[_Candidate]) -> list[_Candidate]:
    if is_mock(llm):
        return sorted(candidates, key=lambda c: (word_overlap(query, c.content), c.score), reverse=True)
    numbered = "\n\n".join(f"[{i}] {c.content[:1200]}" for i, c in enumerate(candidates))
    try:
        data = await llm.complete_json(RERANK_SYSTEM, f"Question: {query}\n\nPassages:\n{numbered}", operation="rerank")
        scores = {int(s["id"]): float(s["score"]) for s in data.get("scores", [])}
    except (LLMError, KeyError, TypeError, ValueError) as exc:
        tm.rag_llm_failures.add(1, {"operation": "rerank"})
        logger.warning("Rerank failed, keeping fused order: %s", exc)
        return candidates
    return sorted(candidates, key=lambda c: (scores.get(candidates.index(c), 0.0), c.score), reverse=True)


ANSWER_SYSTEM = (
    "You help a receptionist answer a caller using ONLY the numbered passages from the business's documents. "
    "Answer in 1-3 short sentences in the language of the question and cite passages like [1]. "
    f'If the passages do not contain the answer, reply exactly: "{NOT_FOUND_ANSWER}"'
)


async def _answer(llm: LLM, query: str, passages: list[Passage]) -> str:
    if not passages:
        return NOT_FOUND_ANSWER
    if is_mock(llm):
        best = max(range(len(passages)), key=lambda i: word_overlap(query, passages[i].content))
        if word_overlap(query, passages[best].content) < 0.2:
            return NOT_FOUND_ANSWER
        body = passages[best].content.split("\n", 1)[-1]
        sentences = re.split(r"(?<=[.!?])\s+", body)
        sentence = max(sentences, key=lambda s: word_overlap(query, s))
        return f"{sentence.strip()} [{best + 1}]"
    numbered = "\n\n".join(f"[{i + 1}] {p.content}" for i, p in enumerate(passages))
    try:
        return await llm.complete_text(
            ANSWER_SYSTEM, f"Question: {query}\n\nPassages:\n{numbered}", 300, operation="answer"
        )
    except LLMError as exc:
        tm.rag_llm_failures.add(1, {"operation": "answer"})
        logger.warning("Answer generation failed: %s", exc)
        return NOT_FOUND_ANSWER


async def search(
    session: AsyncSession,
    embedder: Embedder,
    llm: LLM,
    business_id: uuid.UUID,
    query: str,
    *,
    top_k: int = 5,
    rerank: bool = False,
    answer: bool = False,
    caller: str = "unknown",
) -> SearchResult:
    """`caller` labels the metrics: voice (the caller is waiting on the phone), receptionist or business."""
    start = time.perf_counter()
    outcome = "error"
    with tracer.start_as_current_span(
        "rag.search",
        attributes={
            "business_id": str(business_id),
            "rag.caller": caller,
            "rag.top_k": top_k,
            "rag.rerank": rerank,
            "rag.answer": answer,
        },
    ) as span:
        try:
            result = await _search(session, embedder, llm, business_id, query, top_k, rerank, answer)
            span.set_attribute("rag.passages", len(result.passages))
            outcome = "hit" if result.passages else "empty"
            return result
        finally:
            tm.rag_searches.add(1, {"caller": caller, "outcome": outcome})
            tm.rag_search_duration.record(time.perf_counter() - start, {"caller": caller})


async def _search(session, embedder, llm, business_id, query, top_k, rerank, answer) -> SearchResult:
    query = " ".join(query.split())
    model = embedder.model_name
    vector_ids, keyword_ids = await _retrieve_concurrently(session, embedder, business_id, model, query)
    rankings = {"vector": vector_ids, "keyword": keyword_ids}
    fused = rrf_fuse(rankings)
    keep = max(top_k * 2, 10)
    ordered = sorted(fused, key=lambda cid: fused[cid][0], reverse=True)[:keep]
    loaded = await _load(session, ordered)
    candidates = []
    for cid in ordered:
        if cid in loaded:
            cand = loaded[cid]
            cand.score, cand.sources = fused[cid]
            candidates.append(cand)
    if rerank and candidates:
        with tracer.start_as_current_span("rag.rerank", attributes={"rag.candidates": len(candidates)}):
            candidates = await _rerank(llm, query, candidates)
    passages = [
        Passage(
            chunk_id=str(c.chunk_id),
            document_id=str(c.document_id),
            filename=c.filename,
            heading=c.heading,
            page=c.page,
            content=c.content,
            score=round(c.score, 6),
            sources=c.sources,
        )
        for c in candidates[:top_k]
    ]
    result = SearchResult(query=query, passages=passages)
    if answer:
        with tracer.start_as_current_span("rag.answer", attributes={"rag.passages": len(passages)}):
            result.answer = await _answer(llm, query, passages)
    return result
