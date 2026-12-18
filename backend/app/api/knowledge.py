from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, field_validator

from app.api.business import CurrentBusiness
from app.api.receptionist import AssignedBusiness
from app.deps import SessionDep, require_internal_token
from app.errors import NotFound
from app.llm.provider import LLM, get_llm
from app.models.calls import Call
from app.models.identity import Business
from app.rag import retrieval
from app.rag.embeddings import Embedder, get_embedder
from app.rag.retrieval import SearchResult
from app.services.calls import record_event

router = APIRouter(tags=["knowledge"])
internal_router = APIRouter(prefix="/internal", tags=["internal"], dependencies=[Depends(require_internal_token)])


class SearchRequest(BaseModel):
    query: str = Field(min_length=2, max_length=500)
    answer: bool = False
    top_k: int = Field(default=5, ge=1, le=10)
    rerank: bool | None = None

    @field_validator("query")
    @classmethod
    def _query(cls, v: str) -> str:
        v = " ".join(v.split())
        if len(v) < 2:
            raise ValueError("Query must be at least 2 characters")
        return v


def get_embedder_dep(request: Request) -> Embedder:
    if getattr(request.app.state, "embedder", None) is None:
        request.app.state.embedder = get_embedder(request.app.state.settings)
    return request.app.state.embedder


def get_llm_dep(request: Request) -> LLM:
    if getattr(request.app.state, "llm", None) is None:
        request.app.state.llm = get_llm(request.app.state.settings)
    return request.app.state.llm


async def _search(request: Request, session, business_id: uuid.UUID, body: SearchRequest, caller: str) -> SearchResult:
    rerank = request.app.state.settings.rag_rerank if body.rerank is None else body.rerank
    return await retrieval.search(
        session,
        get_embedder_dep(request),
        get_llm_dep(request),
        business_id,
        body.query,
        top_k=body.top_k,
        rerank=rerank,
        answer=body.answer,
        caller=caller,
    )


@router.post("/api/receptionist/businesses/{business_id}/knowledge/search", response_model=SearchResult)
async def receptionist_search(
    body: SearchRequest, request: Request, business: AssignedBusiness, session: SessionDep
) -> SearchResult:
    return await _search(request, session, business.id, body, "receptionist")


@router.post("/api/business/knowledge/search", response_model=SearchResult)
async def business_search(
    body: SearchRequest, request: Request, business: CurrentBusiness, session: SessionDep
) -> SearchResult:
    return await _search(request, session, business.id, body, "business")


@internal_router.post("/businesses/{business_id}/knowledge/search", response_model=SearchResult)
async def internal_search(
    business_id: uuid.UUID, body: SearchRequest, request: Request, session: SessionDep, call_id: uuid.UUID | None = None
) -> SearchResult:
    if await session.get(Business, business_id) is None:
        raise NotFound("Business not found")
    # The voice agent needs low latency: no LLM rerank unless explicitly requested.
    if body.rerank is None:
        body.rerank = False
    result = await _search(request, session, business_id, body, "voice")
    if call_id is not None and await session.get(Call, call_id) is not None:
        await record_event(
            session,
            call_id,
            "tool.search_knowledge_base",
            {"query": body.query, "top": [p.heading for p in result.passages[:3]]},
        )
        await session.commit()
    return result
