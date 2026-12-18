"""Agent behaviour in LiveKit's text-mode harness (no room, no audio) with the scripted LLM and stub tools."""

from __future__ import annotations

import json

import pytest
from livekit.agents import AgentSession

from app.workers.voice_agent.agent import ReceptionistAgent
from app.workers.voice_agent.prompts import build_instructions
from app.workers.voice_agent.scripted_llm import ScriptedLLM, detect_language
from app.workers.voice_agent.tools import ReceptionistTools

CONTEXT = {
    "business": {
        "name": "Müller Haustechnik GmbH",
        "description": "Plumbing",
        "services": "Boilers",
        "opening_hours": "Mo–Fr 8–18",
        "address": "Berlin",
        "timezone": "Europe/Berlin",
    },
    "today": "2026-11-02",
    "weekday": "Monday",
    "caller_number": "+494066969101",
}


class StubTools(ReceptionistTools):
    def __init__(self) -> None:
        super().__init__(api=None, call_id="c1", business_id="b1")  # type: ignore[arg-type]
        self.calls: list[tuple[str, dict]] = []

    async def get_next_available_slots(self) -> str:
        self.calls.append(("get_next_available_slots", {}))
        return "Free slots on Tuesday 2026-11-03: slot_id=s1 from 09:00 to 09:30."

    async def search_knowledge_base(self, query: str) -> str:
        self.calls.append(("search_knowledge_base", {"query": query}))
        return "Relevant passages: [1] The emergency fee is 89 EUR."

    async def request_human_handoff(self, reason, preferred_language=None, customer_concern=None) -> str:
        self.calls.append(("request_human_handoff", {"preferred_language": preferred_language}))
        return "A receptionist is being connected. Tell the caller to hold for a moment."


@pytest.fixture
async def session_and_tools():
    tools = StubTools()
    async with AgentSession(llm=ScriptedLLM()) as session:
        await session.start(ReceptionistAgent(build_instructions(CONTEXT), tools))
        yield session, tools


async def test_appointment_request_calls_next_slots(session_and_tools) -> None:
    session, tools = session_and_tools
    result = await session.run(user_input="I'd like to book an appointment please")
    result.expect.next_event().is_function_call(name="get_next_available_slots")
    result.expect.next_event().is_function_call_output()
    result.expect.next_event().is_message(role="assistant")
    assert tools.calls == [("get_next_available_slots", {})]


async def test_price_question_searches_the_knowledge_base(session_and_tools) -> None:
    session, tools = session_and_tools
    result = await session.run(user_input="Was kostet der Notdienst?")
    call = result.expect.next_event().is_function_call(name="search_knowledge_base")
    assert "Notdienst" in json.loads(call.event().item.arguments)["query"]
    assert tools.calls[0][0] == "search_knowledge_base"


@pytest.mark.parametrize(
    ("utterance", "language"),
    [
        ("Can I please speak to a human?", "en"),
        ("Ich möchte bitte mit einem Mitarbeiter sprechen", "de"),
        ("Quiero hablar con una persona, por favor", "es"),
        ("Mujhe kisi insaan se baat karni hai", "hi"),
    ],
)
async def test_handoff_request_passes_the_callers_language(session_and_tools, utterance, language) -> None:
    session, tools = session_and_tools
    result = await session.run(user_input=utterance)
    call = result.expect.next_event().is_function_call(name="request_human_handoff")
    assert json.loads(call.event().item.arguments)["preferred_language"] == language
    assert tools.calls == [("request_human_handoff", {"preferred_language": language})]
    result.expect.contains_message(role="assistant")


def test_language_detection_heuristic() -> None:
    assert detect_language("मुझे मदद चाहिए") == "hi"
    assert detect_language("hello there") == "en"


async def test_scripted_llm_saves_name_then_hands_off_in_one_turn(session_and_tools) -> None:
    session, tools = session_and_tools
    saved = []

    async def save(name=None, email=None, phone=None, preferred_language=None, concern=None):
        saved.append(name)
        return "Saved: name."

    tools.save_customer_details = save
    result = await session.run(user_input="Hi, my name is John Smith. Can I please talk to a human receptionist?")
    result.expect.next_event().is_function_call(name="save_customer_details")
    result.expect.skip_next()  # its output
    result.expect.next_event().is_function_call(name="request_human_handoff")
    assert saved == ["John Smith"]
    assert tools.calls == [("request_human_handoff", {"preferred_language": "en"})]
