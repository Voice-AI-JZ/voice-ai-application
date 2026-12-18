"""Compare LLM time-to-first-token for the receptionist prompt. `uv run python -m tests.live.llm_latency`."""

from __future__ import annotations

import asyncio
import statistics
import time

from openai import AsyncOpenAI

from app.config import get_settings
from app.workers.voice_agent.prompts import build_instructions, greeting
from tests.live.test_agent_live import CONTEXT

QUESTIONS = [
    "Do you have an appointment tomorrow morning?",
    "How much is the emergency call-out fee?",
    "Can I speak to a person please?",
]
TOOLS = [
    {"type": "function", "function": {"name": n, "description": d, "parameters": {"type": "object", "properties": p}}}
    for n, d, p in [
        ("get_available_slots", "Free slots on a day", {"date": {"type": "string"}}),
        ("search_knowledge_base", "Search documents", {"query": {"type": "string"}}),
        ("request_human_handoff", "Transfer to a human", {"preferred_language": {"type": "string"}}),
    ]
]


async def ttft(client: AsyncOpenAI, model: str, effort: str | None, question: str) -> tuple[float, str]:
    kwargs = {"reasoning_effort": effort} if effort else {}
    start = time.monotonic()
    stream = await client.chat.completions.create(
        model=model,
        stream=True,
        tools=TOOLS,
        messages=[
            {"role": "system", "content": build_instructions(CONTEXT)},
            {"role": "assistant", "content": greeting(CONTEXT["business"]["name"])},
            {"role": "user", "content": question},
        ],
        **kwargs,
    )
    first, kind = None, "text"
    async for chunk in stream:
        delta = chunk.choices[0].delta if chunk.choices else None
        if delta and (delta.content or delta.tool_calls) and first is None:
            first = time.monotonic() - start
            kind = "tool" if delta.tool_calls else "text"
    return first or (time.monotonic() - start), kind


async def main() -> None:
    client = AsyncOpenAI(api_key=get_settings().secret("openai_api_key"))
    for model, effort in [("gpt-5-nano", "low"), ("gpt-5-nano", "minimal"), ("gpt-4.1-nano", None)]:
        samples = []
        kinds = []
        for q in QUESTIONS * 2:
            t, kind = await ttft(client, model, effort, q)
            samples.append(t)
            kinds.append(kind)
        print(
            f"{model:13} {effort or '-':8} median TTFT {statistics.median(samples):.2f}s "
            f"(min {min(samples):.2f}, max {max(samples):.2f}); first chunk kinds: {kinds}"
        )


if __name__ == "__main__":
    asyncio.run(main())
