from __future__ import annotations

import json

import httpx
import pytest
import respx

from app.workers.voice_agent.api_client import InternalApi
from app.workers.voice_agent.prompts import build_instructions, greeting, transfer_line
from app.workers.voice_agent.tools import BACKEND_TROUBLE, ReceptionistTools

BASE = "http://backend.test"
CALL = "11111111-1111-1111-1111-111111111111"
BIZ = "22222222-2222-2222-2222-222222222222"
SLOT = {"id": "s1", "date": "2026-11-03", "start_time": "09:00", "end_time": "09:30", "status": "available"}


@pytest.fixture
async def tools():
    api = InternalApi(BASE, "secret")
    yield ReceptionistTools(api, CALL, BIZ)
    await api.aclose()


@respx.mock
async def test_slots_on_day_formats_ids_and_times(tools) -> None:
    route = respx.get(f"{BASE}/internal/calls/{CALL}/slots").mock(
        return_value=httpx.Response(200, json={"date": "2026-11-03", "slots": [SLOT]})
    )
    out = await tools.get_available_slots("2026-11-03")
    assert "slot_id=s1 from 09:00 to 09:30" in out and "Tuesday" in out
    assert route.calls[0].request.headers["X-Internal-Token"] == "secret"
    assert route.calls[0].request.url.params["date"] == "2026-11-03"


async def test_bad_date_is_rejected_without_calling_backend(tools) -> None:
    assert "YYYY-MM-DD" in await tools.get_available_slots("tomorrow")


@respx.mock
async def test_next_slots_none_available(tools) -> None:
    respx.get(f"{BASE}/internal/calls/{CALL}/slots/next").mock(
        return_value=httpx.Response(200, json={"date": None, "slots": []})
    )
    assert "no free appointment slots" in await tools.get_next_available_slots()


@respx.mock
async def test_booking_success(tools) -> None:
    route = respx.post(f"{BASE}/internal/calls/{CALL}/bookings").mock(
        return_value=httpx.Response(201, json={**SLOT, "status": "booked"})
    )
    out = await tools.book_appointment("s1", "Max Mustermann", "max@example.com", "+4915112345678")
    assert out.startswith("Booked: Tuesday 2026-11-03 from 09:00 to 09:30 for Max Mustermann")
    assert json.loads(route.calls[0].request.content)["slot_id"] == "s1"


@respx.mock
async def test_taken_slot_offers_alternatives(tools) -> None:
    respx.post(f"{BASE}/internal/calls/{CALL}/bookings").mock(
        return_value=httpx.Response(409, json={"detail": "Slot already booked"})
    )
    respx.get(f"{BASE}/internal/calls/{CALL}/slots/next").mock(
        return_value=httpx.Response(
            200,
            json={"date": "2026-11-03", "slots": [{**SLOT, "id": "s2", "start_time": "10:00", "end_time": "10:30"}]},
        )
    )
    out = await tools.book_appointment("s1", "Max", "max@example.com", "+4915112345678")
    assert "just taken" in out and "slot_id=s2" in out


@respx.mock
async def test_network_error_becomes_speakable_message(tools) -> None:
    respx.get(f"{BASE}/internal/calls/{CALL}/slots/next").mock(side_effect=httpx.ConnectError("refused"))
    assert await tools.get_next_available_slots() == BACKEND_TROUBLE


@respx.mock
async def test_save_details_tracks_preferred_language(tools) -> None:
    route = respx.patch(f"{BASE}/internal/calls/{CALL}/customer").mock(
        return_value=httpx.Response(200, json={"saved": {"name": "Max", "preferred_language": "de"}})
    )
    out = await tools.save_customer_details(name="Max", preferred_language="DE-de")
    assert out == "Saved: name, preferred_language."
    assert json.loads(route.calls[0].request.content) == {"name": "Max", "preferred_language": "de"}
    assert tools.preferred_language == "de"


@respx.mock
async def test_knowledge_search_strips_headers(tools) -> None:
    respx.post(f"{BASE}/internal/businesses/{BIZ}/knowledge/search").mock(
        return_value=httpx.Response(
            200, json={"passages": [{"content": "Document: faq.md | Section: Fees\nThe fee is 89 EUR."}]}
        )
    )
    out = await tools.search_knowledge_base("fee")
    assert "[1] The fee is 89 EUR." in out and "Document:" not in out


@respx.mock
@pytest.mark.parametrize(
    ("status", "expected"),
    [("offered", "being connected"), ("no_receptionist_available", "callback"), ("already_in_progress", "already")],
)
async def test_handoff_outcomes(tools, status, expected) -> None:
    route = respx.post(f"{BASE}/internal/calls/{CALL}/request-handoff").mock(
        return_value=httpx.Response(200, json={"status": status})
    )
    tools.preferred_language = "hi"
    out = await tools.request_human_handoff("caller asked for a person", None, "Needs help with a quote")
    assert expected in out
    assert json.loads(route.calls[0].request.content)["preferred_language"] == "hi"  # falls back to saved language


def test_prompt_contains_business_facts_and_rules() -> None:
    context = {
        "business": {
            "name": "Müller Haustechnik GmbH",
            "description": "Plumbing",
            "services": "Boiler repair",
            "opening_hours": "Mo–Fr 8–18",
            "address": "Berlin",
            "timezone": "Europe/Berlin",
        },
        "today": "2026-11-02",
        "weekday": "Monday",
        "caller_number": "+494066969101",
    }
    prompt = build_instructions(context)
    for fact in (
        "Müller Haustechnik GmbH",
        "Boiler repair",
        "Mo–Fr 8–18",
        "Monday, 2026-11-02",
        "+494066969101",
        "search_knowledge_base",
        "request_human_handoff",
        "preferred_language",
        "john.smith@example.com",
    ):
        assert fact in prompt
    assert "Müller Haustechnik GmbH" in greeting("Müller Haustechnik GmbH")
    # English is the default: the greeting has no German in it, whatever the business is called.
    assert greeting("X").startswith("Hello, thank you for calling X.")
    assert not {"Guten", "Tag", "Sie", "hier", "Ihnen"} & set(greeting("X").replace(".", " ").split())
    assert "English is the default language" in prompt
    assert transfer_line("de").startswith("Einen Moment") and transfer_line(None).startswith("One moment")


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        ("John dot Smith at Example dot com", "john.smith@example.com"),
        ("anna underscore b at web dot de", "anna_b@web.de"),
        ("max punkt mustermann ät gmx punkt de", "max.mustermann@gmx.de"),
        ("ok@example.com", "ok@example.com"),
    ],
)
def test_spoken_emails_are_normalised(spoken: str, expected: str) -> None:
    from app.workers.voice_agent.tools import normalize_spoken_email

    assert normalize_spoken_email(spoken) == expected


async def test_transcript_flush_waits_for_in_flight_post() -> None:
    """Regression: flush() used to return once the queue was empty, cancelling the last post mid-request."""
    import asyncio
    from types import SimpleNamespace

    from app.workers.voice_agent.agent import TranscriptRecorder

    posted = []

    class SlowApi:
        async def add_transcript(self, call_id, seq, speaker, text, language):
            await asyncio.sleep(0.3)
            posted.append((seq, speaker, text))

    recorder = TranscriptRecorder(SlowApi(), "call-1")  # type: ignore[arg-type]
    recorder.on_item(SimpleNamespace(item=SimpleNamespace(role="assistant", text_content="Goodbye!")))
    await asyncio.sleep(0.05)  # the drainer has taken the item; the queue is now empty
    await recorder.flush()
    assert posted == [(0, "agent", "Goodbye!")]
