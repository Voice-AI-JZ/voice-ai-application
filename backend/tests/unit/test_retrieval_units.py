from __future__ import annotations

import uuid

from app.llm.provider import LLMError, MockLLM
from app.rag.retrieval import NOT_FOUND_ANSWER, Passage, _answer, _Candidate, _keyword_query, _rerank


def _cand(text: str, score: float) -> _Candidate:
    return _Candidate(uuid.uuid4(), uuid.uuid4(), "doc.md", None, None, text, score, ["vector"])


class FailingLLM:
    model_name = "failing"

    async def complete_json(self, *_a, **_k):
        raise LLMError("timeout")

    async def complete_text(self, *_a, **_k):
        raise LLMError("timeout")


async def test_rerank_falls_back_to_fused_order_on_llm_error() -> None:
    cands = [_cand("first", 0.03), _cand("second", 0.02)]
    assert await _rerank(FailingLLM(), "question", cands) == cands


async def test_mock_rerank_prefers_word_overlap() -> None:
    cands = [_cand("opening hours monday", 0.03), _cand("emergency fee is 89 EUR", 0.02)]
    ranked = await _rerank(MockLLM(), "what is the emergency fee", cands)
    assert ranked[0].content.startswith("emergency")


async def test_answer_falls_back_when_llm_fails() -> None:
    passage = Passage(
        chunk_id="c", document_id="d", filename="f", heading=None, page=None, content="x", score=1, sources=["vector"]
    )
    assert await _answer(FailingLLM(), "q", [passage]) == NOT_FOUND_ANSWER
    assert await _answer(MockLLM(), "q", []) == NOT_FOUND_ANSWER


def test_keyword_query_ors_meaningful_terms_and_keeps_codes() -> None:
    assert _keyword_query("What is the WP-2040 plan?") == "What OR the OR WP-2040 OR plan"
    assert _keyword_query("a b") == ""
