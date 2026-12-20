"""Request parameters of the real LLM client. The API rejects unsupported reasoning settings with an error 400."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.config import Settings
from app.llm.provider import OpenAILLM


@pytest.mark.parametrize(("model", "effort"), [(None, "none"), ("gpt-5.4-mini", "none"), ("gpt-4.1-mini", None)])
async def test_reasoning_is_off_for_reasoning_models_and_unset_for_others(model, effort) -> None:
    llm = OpenAILLM(Settings(openai_api_key="k", **({"llm_model": model} if model else {})))
    sent = {}

    async def create(**kwargs):
        sent.update(kwargs)
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])

    llm._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    assert await llm.complete_text("system", "user") == "ok"
    assert sent.get("reasoning_effort") == effort


def test_voice_default_model_accepts_function_tools() -> None:
    """gpt-6-luna takes function tools on the chat completions API only without reasoning."""
    fields = Settings.model_fields
    assert (fields["voice_llm_model"].default, fields["voice_llm_reasoning_effort"].default) == ("gpt-6-luna", "none")
