"""Tool implementations for the AI receptionist. Each returns a short string for the LLM; failures become a
speakable sentence instead of an exception so the conversation can continue."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable
from datetime import date

from app.telemetry import metrics as tm
from app.workers.voice_agent.api_client import InternalApi, InternalApiError
from app.workers.voice_agent.prompts import LANGUAGE_NAMES

logger = logging.getLogger(__name__)


async def measured[T](tool: str, call: Awaitable[T]) -> T:
    """Record `voice.tool_latency{tool}` and `voice.tool_calls{tool, outcome}` around one API round trip.
    outcome: ok | rejected (4xx: taken slot, invalid details) | backend_error (unreachable or 5xx)."""
    start = time.perf_counter()
    outcome = "ok"
    try:
        return await call
    except InternalApiError as exc:
        outcome = "rejected" if 400 <= exc.status < 500 else "backend_error"
        raise
    except Exception:
        outcome = "backend_error"
        raise
    finally:
        tm.voice_tool_latency.record(time.perf_counter() - start, {"tool": tool})
        tm.voice_tool_calls.add(1, {"tool": tool, "outcome": outcome})


BACKEND_TROUBLE = "The booking system is not reachable right now. Apologise and offer to take a message or call back."


_SPOKEN_EMAIL_PARTS = [
    (r"\s*\b(?:at|ät|arroba|बजे)\b\s*", "@"),
    (r"\s*\b(?:dot|punkt|punto|डॉट)\b\s*", "."),
    (r"\s*\b(?:underscore|unterstrich)\b\s*", "_"),
    (r"\s*\b(?:dash|hyphen|minus|bindestrich)\b\s*", "-"),
]


def normalize_spoken_email(value: str | None) -> str | None:
    """Speech-to-text often returns 'john dot smith at example dot com'; turn it into john.smith@example.com."""
    if not value:
        return value
    text = value.strip().lower()
    if "@" not in text:
        for pattern, replacement in _SPOKEN_EMAIL_PARTS:
            text = re.sub(pattern, replacement, text)
    return re.sub(r"\s+", "", text).strip(".")


def _format_slots(day: str | None, slots: list[dict], limit: int = 6) -> str:
    if not slots:
        return f"There are no free appointment slots on {day}." if day else "There are no free appointment slots."
    weekday = date.fromisoformat(day).strftime("%A") if day else ""
    items = "; ".join(f"slot_id={s['id']} from {s['start_time']} to {s['end_time']}" for s in slots[:limit])
    more = f" (and {len(slots) - limit} more)" if len(slots) > limit else ""
    return f"Free slots on {weekday} {day}: {items}{more}."


class ReceptionistTools:
    def __init__(self, api: InternalApi, call_id: str, business_id: str):
        self.api = api
        self.call_id = call_id
        self.business_id = business_id
        self.preferred_language: str | None = None
        self.last_handoff_status: str | None = None

    async def get_available_slots(self, day: str) -> str:
        try:
            date.fromisoformat(day)
        except ValueError:
            return "The date must be in YYYY-MM-DD format. Ask the caller which day they mean."
        try:
            data = await measured("get_available_slots", self.api.slots_on(self.call_id, day))
        except InternalApiError as exc:
            logger.warning("slots_on failed: %s", exc)
            return BACKEND_TROUBLE
        return _format_slots(data["date"], data["slots"])

    async def get_next_available_slots(self) -> str:
        try:
            data = await measured("get_next_available_slots", self.api.next_slots(self.call_id))
        except InternalApiError as exc:
            logger.warning("next_slots failed: %s", exc)
            return BACKEND_TROUBLE
        if not data.get("date"):
            return "There are currently no free appointment slots at all. Offer to take a message for a callback."
        return _format_slots(data["date"], data["slots"])

    async def book_appointment(
        self, slot_id: str, customer_name: str, customer_email: str, customer_phone: str, notes: str = ""
    ) -> str:
        customer_email = normalize_spoken_email(customer_email) or customer_email
        try:
            slot = await measured(
                "book_appointment",
                self.api.book(
                    self.call_id,
                    slot_id=slot_id,
                    customer_name=customer_name,
                    customer_email=customer_email,
                    customer_phone=customer_phone,
                    notes=notes,
                ),
            )
        except InternalApiError as exc:
            if exc.status == 409:
                alternatives = await self.get_next_available_slots()
                return f"That slot was just taken or is no longer available. Offer an alternative. {alternatives}"
            if exc.status == 422:
                return f"The booking details were rejected ({exc.detail}). Ask the caller to repeat them."
            if exc.status == 404:
                return "That slot does not exist. Look up the free slots again."
            logger.warning("book failed: %s", exc)
            return BACKEND_TROUBLE
        weekday = date.fromisoformat(slot["date"]).strftime("%A")
        return (
            f"Booked: {weekday} {slot['date']} from {slot['start_time']} to {slot['end_time']} for "
            f"{customer_name}. Confirm this to the caller."
        )

    async def save_customer_details(
        self,
        name: str | None = None,
        email: str | None = None,
        phone: str | None = None,
        preferred_language: str | None = None,
        concern: str | None = None,
    ) -> str:
        email = normalize_spoken_email(email)
        if preferred_language:
            preferred_language = preferred_language.strip().lower()[:2]
            if preferred_language not in LANGUAGE_NAMES:
                preferred_language = None
            else:
                self.preferred_language = preferred_language
        try:
            result = await measured(
                "save_customer_details",
                self.api.save_customer(
                    self.call_id,
                    name=name,
                    email=email,
                    phone=phone,
                    preferred_language=preferred_language,
                    concern=concern,
                ),
            )
        except InternalApiError as exc:
            if exc.status == 422:
                return f"Some details were invalid ({exc.detail}); ask the caller to repeat them."
            logger.warning("save_customer failed: %s", exc)
            return "Noted."  # not worth interrupting the caller for
        saved = ", ".join(result.get("saved", {}).keys()) or "nothing new"
        return f"Saved: {saved}."

    async def search_knowledge_base(self, query: str) -> str:
        try:
            data = await measured("search_knowledge_base", self.api.search(self.business_id, query, self.call_id))
        except InternalApiError as exc:
            logger.warning("search failed: %s", exc)
            return "The knowledge base is not reachable. Say you will find out and offer a callback."
        passages = data.get("passages", [])
        if not passages:
            return (
                "Nothing relevant was found in the business documents. Do not guess; offer a callback or a colleague."
            )
        snippets = "\n".join(f"[{i + 1}] {p['content'].split(chr(10), 1)[-1][:700]}" for i, p in enumerate(passages))
        return f"Relevant passages from the business documents (answer only from these):\n{snippets}"

    async def request_human_handoff(
        self, reason: str, preferred_language: str | None = None, customer_concern: str | None = None
    ) -> str:
        language = (preferred_language or self.preferred_language or "").strip().lower()[:2] or None
        try:
            result = await measured(
                "request_human_handoff",
                self.api.request_handoff(
                    self.call_id, reason=reason, preferred_language=language, customer_concern=customer_concern
                ),
            )
        except InternalApiError as exc:
            logger.warning("request_handoff failed: %s", exc)
            return "Transferring is not possible right now. Apologise and offer to book a callback appointment."
        status = result.get("status")
        self.last_handoff_status = status
        language_name = LANGUAGE_NAMES.get(language or "", "the caller's language")
        if status == "offered":
            return f"A {language_name}-speaking receptionist is being connected. Tell the caller to hold for a moment."
        if status == "already_in_progress":
            return "A receptionist is already being connected. Ask the caller to hold."
        if status == "ended":
            return "The call has ended."
        return (
            f"No {language_name}-speaking receptionist is available right now. Apologise and offer to book a "
            "callback appointment instead."
        )
