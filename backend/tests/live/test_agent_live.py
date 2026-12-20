"""The receptionist agent with the real gpt-6-luna (text mode, stub tools). `uv run pytest tests/live/test_agent_live.py -m live -s`."""

from __future__ import annotations

import pytest
from livekit.agents import AgentSession, ChatContext
from livekit.plugins import openai

from app.config import get_settings
from app.workers.voice_agent.agent import ReceptionistAgent
from app.workers.voice_agent.prompts import build_instructions, greeting
from app.workers.voice_agent.tools import ReceptionistTools

pytestmark = pytest.mark.live

CONTEXT = {
    "business": {
        "name": "Müller Haustechnik GmbH",
        "description": "Family-run plumbing, heating and sanitary company in Berlin.",
        "services": "Heating installation; boiler repair; bathroom renovation; emergency service.",
        "opening_hours": "Monday–Friday 08:00–18:00, Saturday 09:00–13:00.",
        "address": "Schönhauser Allee 120, 10437 Berlin",
        "timezone": "Europe/Berlin",
    },
    "today": "2026-11-02",
    "weekday": "Monday",
    "caller_number": "+494066969102",
}


class RecordingTools(ReceptionistTools):
    def __init__(self) -> None:
        super().__init__(api=None, call_id="c1", business_id="b1")  # type: ignore[arg-type]
        self.calls: list[tuple[str, dict]] = []

    async def get_available_slots(self, day: str) -> str:
        self.calls.append(("get_available_slots", {"date": day}))
        return f"Free slots on Tuesday {day}: slot_id=s1 from 09:00 to 09:30; slot_id=s2 from 14:00 to 14:30."

    async def get_next_available_slots(self) -> str:
        self.calls.append(("get_next_available_slots", {}))
        return "Free slots on Tuesday 2026-11-03: slot_id=s1 from 09:00 to 09:30."

    async def save_customer_details(self, name=None, email=None, phone=None, preferred_language=None, concern=None):
        self.calls.append(("save_customer_details", {"preferred_language": preferred_language}))
        return "Saved."

    async def search_knowledge_base(self, query: str) -> str:
        self.calls.append(("search_knowledge_base", {"query": query}))
        return (
            "Relevant passages from the business documents (answer only from these):\n"
            "[1] Die Anfahrtspauschale im Notdienst beträgt 89 EUR werktags und 129 EUR nachts und am Wochenende."
        )

    async def request_human_handoff(self, reason, preferred_language=None, customer_concern=None) -> str:
        self.calls.append(("request_human_handoff", {"preferred_language": preferred_language}))
        return "An English-speaking receptionist is being connected. Tell the caller to hold for a moment."


def _llm():
    s = get_settings()
    return openai.LLM(
        model=s.voice_llm_model, api_key=s.secret("openai_api_key"), reasoning_effort=s.voice_llm_reasoning_effort
    )


async def _session(tools: RecordingTools):
    # As in a real call, the conversation starts with the agent's spoken greeting.
    history = ChatContext.empty()
    history.add_message(role="assistant", content=greeting(CONTEXT["business"]["name"]))
    session = AgentSession(llm=_llm())
    await session.start(ReceptionistAgent(build_instructions(CONTEXT), tools, chat_ctx=history))
    return session


def _assistant_text(result) -> str:
    return " ".join(
        e.item.text_content or "" for e in result.events if e.type == "message" and e.item.role == "assistant"
    )


async def test_tomorrow_appointment_uses_slot_lookup_with_correct_date() -> None:
    tools = RecordingTools()
    async with await _session(tools) as session:
        result = await session.run(user_input="Hi, do you have an appointment available tomorrow?")
        reply = _assistant_text(result)
        print("calls:", tools.calls, "| reply:", reply)
    lookups = [c for c in tools.calls if c[0] in ("get_available_slots", "get_next_available_slots")]
    assert lookups, tools.calls
    assert ("get_available_slots", {"date": "2026-11-03"}) in tools.calls
    # The greeting is in German: the reply must still follow the caller's language.
    assert any(m in f" {reply} " for m in (" the ", " we ", " have ", " you ", " at ")), reply


async def test_request_for_a_person_hands_off_in_english() -> None:
    tools = RecordingTools()
    async with await _session(tools) as session:
        result = await session.run(user_input="I want to speak to a person please. I speak English.")
        print("turn 1 calls:", tools.calls, "| reply:", _assistant_text(result))
        if not any(c[0] == "request_human_handoff" for c in tools.calls):
            # the agent may first confirm the preferred language, as instructed
            result = await session.run(user_input="Yes, English. Please transfer me to a person now.")
            print("turn 2 calls:", tools.calls, "| reply:", _assistant_text(result))
    handoffs = [c for c in tools.calls if c[0] == "request_human_handoff"]
    assert handoffs and handoffs[0][1]["preferred_language"] == "en", tools.calls


async def test_german_price_question_uses_knowledge_and_answers_in_german() -> None:
    tools = RecordingTools()
    async with await _session(tools) as session:
        result = await session.run(user_input="Guten Tag, was kostet bei Ihnen ein Notdienst?")
        reply = _assistant_text(result)
        print("calls:", tools.calls, "| reply:", reply)
    assert any(c[0] == "search_knowledge_base" for c in tools.calls), tools.calls
    assert "89" in reply or "129" in reply
    german_markers = (" der ", " die ", " und ", " Euro", " beträgt", " Notdienst", " Sie ")
    assert any(m in f" {reply} " for m in german_markers), reply
