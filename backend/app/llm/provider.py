"""Backend LLM utilities (reranking, grounded answers). `openai` uses the cheapest model; `mock` is deterministic."""

from __future__ import annotations

import json
import re
from typing import Any, Protocol

from app.config import Settings
from app.telemetry.usage import record_error, record_usage


class LLMError(Exception):
    pass


class LLM(Protocol):
    model_name: str

    # `operation` labels token usage and errors: rerank | answer | other.
    async def complete_text(
        self, system: str, user: str, max_output_tokens: int = 400, *, operation: str = "other"
    ) -> str: ...

    async def complete_json(
        self, system: str, user: str, max_output_tokens: int = 600, *, operation: str = "other"
    ) -> dict[str, Any]: ...


class OpenAILLM:
    def __init__(self, settings: Settings):
        from openai import AsyncOpenAI

        self.model_name = settings.llm_model
        self._client = AsyncOpenAI(api_key=settings.secret("openai_api_key"), timeout=30, max_retries=2)

    def _reasoning(self) -> dict[str, Any]:
        # These are reasoning models (default effort: medium); "none" keeps latency and cost lowest.
        return {"reasoning_effort": "none"} if self.model_name.startswith(("gpt-5.", "gpt-6")) else {}

    async def complete_text(
        self, system: str, user: str, max_output_tokens: int = 400, *, operation: str = "other"
    ) -> str:
        try:
            resp = await self._client.chat.completions.create(
                model=self.model_name,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                max_completion_tokens=max_output_tokens,
                **self._reasoning(),
            )
        except Exception as exc:
            record_error(operation, exc)
            raise LLMError(str(exc)) from exc
        record_usage(operation, resp.usage)
        return (resp.choices[0].message.content or "").strip()

    async def complete_json(
        self, system: str, user: str, max_output_tokens: int = 600, *, operation: str = "other"
    ) -> dict[str, Any]:
        try:
            resp = await self._client.chat.completions.create(
                model=self.model_name,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format={"type": "json_object"},
                max_completion_tokens=max_output_tokens,
                **self._reasoning(),
            )
            record_usage(operation, resp.usage)
            return json.loads(resp.choices[0].message.content or "{}")
        except Exception as exc:
            record_error(operation, exc)
            raise LLMError(str(exc)) from exc


_STOPWORDS = {
    "the",
    "and",
    "you",
    "your",
    "for",
    "are",
    "can",
    "what",
    "how",
    "does",
    "with",
    "our",
    "have",
    "this",
    "that",
    "from",
    "which",
    "when",
    "will",
    "also",
    "much",
    "der",
    "die",
    "das",
    "und",
    "ist",
    "ein",
    "eine",
    "wie",
    "was",
    "ich",
    "sie",
    "mit",
    "für",
    "den",
    "dem",
    "des",
    "ihr",
    "wir",
    "hoch",
}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.casefold()) if len(w) > 2 and w not in _STOPWORDS}


class MockLLM:
    """Offline stand-in: relevance by word overlap, answers by extracting the best-matching sentence."""

    model_name = "mock-llm"

    async def complete_text(
        self, system: str, user: str, max_output_tokens: int = 400, *, operation: str = "other"
    ) -> str:
        return "Mock answer."

    async def complete_json(
        self, system: str, user: str, max_output_tokens: int = 600, *, operation: str = "other"
    ) -> dict[str, Any]:
        return {}


def get_llm(settings: Settings) -> LLM:
    return OpenAILLM(settings) if settings.llm_provider == "openai" else MockLLM()


def is_mock(llm: LLM) -> bool:
    return isinstance(llm, MockLLM)


def word_overlap(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / (len(wa) or 1)
