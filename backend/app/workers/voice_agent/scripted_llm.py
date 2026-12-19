"""A deterministic, keyword-driven stand-in for the LLM (VOICE_LLM_PROVIDER=mock).

It lets the whole voice pipeline — STT, tools, handoff, TTS — run end to end without paying for an LLM.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from livekit.agents import llm
from livekit.agents.llm import ChatChunk, ChoiceDelta, FunctionToolCall
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN, APIConnectOptions, NotGivenOr

HUMAN_WORDS = (
    "human",
    "person",
    "agent",
    "receptionist",
    "colleague",
    "someone",
    "mensch",
    "mitarbeiter",
    "kollege",
    "kollegin",
    "insaan",
    "aadmi",
    "इंसान",
    "व्यक्ति",
    "humano",
    "persona",
    "alguien",
)
APPOINTMENT_WORDS = ("appointment", "termin", "slot", "book", "cita", "reservar", "अपॉइंटमेंट")
QUESTION_WORDS = (
    "price",
    "cost",
    "fee",
    "how much",
    "kostet",
    "preis",
    "gebühr",
    "notdienst",
    "warranty",
    "garantie",
    "precio",
    "cuánto",
    "emergency",
)

GERMAN = (
    "ich",
    "sie",
    "bitte",
    "möchte",
    "mit",
    "einem",
    "einen",
    "termin",
    "kostet",
    "sprechen",
    "guten",
    "hallo",
    "ja",
    "nein",
    "mein",
    "deutsch",
)
SPANISH = ("quiero", "hablar", "con", "una", "por", "favor", "persona", "hola", "necesito", "español", "sí")
HINDI = ("mujhe", "kya", "hai", "baat", "karni", "chahiye", "namaste", "hindi", "aap")


def detect_language(text: str) -> str:
    lowered = text.casefold()
    if re.search(r"[ऀ-ॿ]", text):
        return "hi"
    words = set(re.findall(r"\w+", lowered))
    scores = {"de": len(words & set(GERMAN)), "es": len(words & set(SPANISH)), "hi": len(words & set(HINDI))}
    best = max(scores, key=scores.get)
    return best if scores[best] > 0 else "en"


REPLIES = {
    "en": "Thanks. How else can I help you?",
    "de": "Danke. Wie kann ich Ihnen sonst helfen?",
    "es": "Gracias. ¿En qué más puedo ayudarle?",
    "hi": "धन्यवाद। मैं और कैसे मदद कर सकता हूँ?",
}


def _item_type(item: Any) -> str:
    return getattr(item, "type", "")


def _text(item: Any) -> str:
    return getattr(item, "text_content", None) or ""


NAME_PATTERN = re.compile(
    r"(?:my name is|this is|ich hei(?:ß|ss)e|mein name ist|me llamo|mi nombre es|mera naam)\s+"
    r"([A-ZÄÖÜ][\w'-]+(?:\s+[A-ZÄÖÜ][\w'-]+)?)",
    re.IGNORECASE,
)


def extract_name(text: str) -> str | None:
    match = NAME_PATTERN.search(text)
    return match.group(1).strip() if match else None


def decide(chat_ctx: llm.ChatContext) -> tuple[str | None, tuple[str, dict] | None]:
    """Return (reply_text, None) or (None, (tool_name, arguments)).

    Within one caller turn it may chain tools (e.g. save the caller's name, then hand off), never repeating one.
    """
    items = list(chat_ctx.items)
    user_indices = [i for i, x in enumerate(items) if _item_type(x) == "message" and getattr(x, "role", "") == "user"]
    if not user_indices:
        return REPLIES["en"], None
    last_user = items[user_indices[-1]]
    user_text = _text(last_user)
    language = detect_language(" ".join(_text(items[i]) for i in user_indices[-3:]))
    called = {getattr(x, "name", "") for x in items[user_indices[-1] + 1 :] if _item_type(x) == "function_call"}

    name = extract_name(user_text)
    if name and "save_customer_details" not in called:
        return None, ("save_customer_details", {"name": name, "preferred_language": language})

    lowered = user_text.casefold()
    if any(w in lowered for w in HUMAN_WORDS):
        intent = (
            "request_human_handoff",
            {
                "reason": "Caller asked to speak to a person",
                "preferred_language": language,
                "customer_concern": f"Caller said: {user_text[:200]}",
            },
        )
    elif any(w in lowered for w in APPOINTMENT_WORDS):
        intent = ("get_next_available_slots", {})
    elif any(w in lowered for w in QUESTION_WORDS):
        intent = ("search_knowledge_base", {"query": user_text[:300]})
    else:
        intent = None
    if intent and intent[0] not in called:
        return None, intent

    last = items[-1]
    if _item_type(last) == "function_call_output":
        output = getattr(last, "output", "")
        return f"{output.split('. ')[0].rstrip('.')}.", None
    return REPLIES[language], None


class ScriptedLLM(llm.LLM):
    @property
    def model(self) -> str:
        return "scripted-mock"

    @property
    def provider(self) -> str:
        return "mock"

    def chat(
        self,
        *,
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool] | None = None,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        parallel_tool_calls: NotGivenOr[bool] = NOT_GIVEN,
        tool_choice: NotGivenOr[llm.ToolChoice] = NOT_GIVEN,
        extra_kwargs: NotGivenOr[dict[str, Any]] = NOT_GIVEN,
    ) -> llm.LLMStream:
        return _ScriptedStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class _ScriptedStream(llm.LLMStream):
    async def _run(self) -> None:
        text, tool = decide(self._chat_ctx)
        request_id = uuid.uuid4().hex
        if tool is not None:
            name, arguments = tool
            self._event_ch.send_nowait(
                ChatChunk(
                    id=request_id,
                    delta=ChoiceDelta(
                        role="assistant",
                        tool_calls=[
                            FunctionToolCall(
                                name=name, arguments=json.dumps(arguments), call_id=f"call_{uuid.uuid4().hex[:12]}"
                            )
                        ],
                    ),
                )
            )
            return
        for piece in re.findall(r"\S+\s*", text or ""):
            self._event_ch.send_nowait(ChatChunk(id=request_id, delta=ChoiceDelta(role="assistant", content=piece)))
