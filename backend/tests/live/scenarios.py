"""F13 live scenario run: real LiveKit + Deepgram + gpt-5-nano + ElevenLabs + S3 + OpenAI embeddings.

    uv run python -m app.scripts.devstack --e2e --live --voice      # terminal 1 (fresh e2e DB, real models)
    uv run python -m tests.live.scenarios [--only S2,S3]            # terminal 2

Callers are scripted LiveKit participants speaking TTS audio; receptionists use exactly the backend paths the browser
uses (WebSocket ticket + heartbeats, accept, real LiveKit join, ready, complete). Writes docs/verification/F13-run.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import sqlalchemy as sa
import websockets
from livekit import rtc

from app.config import to_sync_database_url
from tests.live.caller_bot import CallerBot

API = "http://127.0.0.1:8000"
E2E_DB = "postgresql://voiceai:voiceai@127.0.0.1:55432/voiceai_e2e"
BUSINESS_NUMBER = "+493023125100"
REPORT = Path(__file__).resolve().parents[3] / "docs" / "verification" / "F13-run.md"
RECEPTIONISTS = {
    "anna": ("anna.schmidt@egroup.demo", ["de", "en"]),
    "ravi": ("ravi.kumar@egroup.demo", ["en", "hi"]),
    "lukas": ("lukas.weber@egroup.demo", ["de"]),
    "sofia": ("sofia.garcia@egroup.demo", ["es", "en", "it"]),
}
FAQ = """# Müller Haustechnik — Emergency service and fees

## Emergency call-out fee
Our emergency call-out fee is 89 EUR on weekdays during the day and 129 EUR at night, on weekends and on public
holidays. Emergencies are burst pipes, gas smells and complete heating failure.

## Warranty
All installations come with a 5-year warranty on labour.
"""

engine = sa.create_engine(to_sync_database_url(E2E_DB))


def db(query: str, **params):
    with engine.connect() as conn:
        return conn.execute(sa.text(query), params).all()


class ReceptionistClient:
    def __init__(self, name: str):
        self.name = name
        self.email, self.languages = RECEPTIONISTS[name]
        self.events: list[dict] = []
        self.room: rtc.Room | None = None

    async def connect(self) -> None:
        async with httpx.AsyncClient(base_url=API, timeout=30) as c:
            r = await c.post(
                "/api/auth/login", json={"email": self.email, "password": "Reception@123", "role": "receptionist"}
            )
            self.token = r.json()["access_token"]
            self.id = (await c.get("/api/auth/me", headers=self.headers)).json()["id"]
            ticket = (await c.post("/api/realtime/ticket", headers=self.headers)).json()["ticket"]
        self.ws = await websockets.connect(f"ws://127.0.0.1:8000/ws?ticket={ticket}")
        self._reader = asyncio.create_task(self._read())
        self._heartbeat = asyncio.create_task(self._beat())

    @property
    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    async def _read(self) -> None:
        async for raw in self.ws:
            self.events.append(json.loads(raw))

    async def _beat(self) -> None:
        while True:
            await asyncio.sleep(15)
            await self.ws.send(json.dumps({"type": "heartbeat"}))

    def offers_for(self, call_id: str) -> list[dict]:
        return [e for e in self.events if e.get("type") == "handoff.offered" and e.get("call_id") == call_id]

    async def wait_event(self, type_: str, call_id: str, timeout: float = 45) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for e in self.events:
                if e.get("type") == type_ and e.get("call_id") == call_id:
                    return e
            await asyncio.sleep(0.2)
        raise TimeoutError(f"{self.name}: no {type_} for {call_id}")

    async def accept(self, offer: dict) -> None:
        async with httpx.AsyncClient(base_url=API, timeout=30) as c:
            r = await c.post(
                f"/api/calls/{offer['call_id']}/accept", json={"handoff_id": offer["handoff_id"]}, headers=self.headers
            )
            r.raise_for_status()
            joined = r.json()
            self.room = rtc.Room()
            await self.room.connect(joined["serverUrl"], joined["participantToken"])
            for attempt in range(8):
                ready = await c.post(
                    f"/api/calls/{offer['call_id']}/receptionist-ready",
                    json={"handoff_id": offer["handoff_id"]},
                    headers=self.headers,
                )
                if ready.status_code == 200:
                    return
                await asyncio.sleep(0.5 * (attempt + 1))
            raise RuntimeError(f"ready failed: {ready.text}")

    async def decline(self, offer: dict) -> None:
        async with httpx.AsyncClient(base_url=API, timeout=30) as c:
            await c.post(
                f"/api/calls/{offer['call_id']}/decline", json={"handoff_id": offer["handoff_id"]}, headers=self.headers
            )

    async def complete(self, call_id: str) -> None:
        async with httpx.AsyncClient(base_url=API, timeout=30) as c:
            await c.post(f"/api/calls/{call_id}/complete", headers=self.headers)
        if self.room:
            await self.room.disconnect()
            self.room = None


@dataclass
class Result:
    sid: str
    title: str
    passed: bool = False
    notes: list[str] = field(default_factory=list)
    call_ids: list[str] = field(default_factory=list)
    latencies: list[float] = field(default_factory=list)
    agent_chars: int = 0
    seconds: float = 0.0


def looks_like(text: str, lang: str) -> bool:
    t = f" {text.lower()} "
    if lang == "hi":
        return bool(re.search(r"[ऀ-ॿ]", text))
    markers = {
        "de": [" sie ", " ich ", " bitte", " einen moment", " verbinde", " gerne", " ihnen", " leider", "kollegin"],
        "es": [" usted", " por favor", " un momento", " lo siento", " le ", " persona", " gracias", " compañer"],
        "en": [" you ", " please", " the ", " i'm ", " connect", " moment"],
    }[lang]
    return any(m in t for m in markers)


def call_evidence(call_id: str) -> dict:
    events = db("select type, data from call_events where call_id = :c order by created_at", c=uuid.UUID(call_id))
    transcript = db(
        "select speaker, text from call_transcript_entries where call_id = :c order by seq", c=uuid.UUID(call_id)
    )
    return {"events": [(t, d) for t, d in events], "transcript": [(s, x) for s, x in transcript]}


def agent_replies_after_caller(evidence: dict) -> list[str]:
    """Agent turns persisted after the caller first spoke (excludes the fixed German greeting)."""
    rows = evidence["transcript"]
    first_customer = next((i for i, (speaker, _) in enumerate(rows) if speaker == "customer"), len(rows))
    return [text for speaker, text in rows[first_customer:] if speaker == "agent"]


def offered_to(evidence: dict, names_by_id: dict[str, str]) -> list[str]:
    return [names_by_id.get(d.get("receptionist_id"), "?") for t, d in evidence["events"] if t == "handoff_offered"]


async def wait_offer(clients: dict[str, ReceptionistClient], call_id: str, timeout: float = 60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for client in clients.values():
            offers = client.offers_for(call_id)
            if offers:
                return client, offers[-1]
        await asyncio.sleep(0.2)
    return None, None


async def new_caller(number: str) -> CallerBot:
    bot = CallerBot(API, number, BUSINESS_NUMBER)
    await bot.start()
    await bot.wait_for_agent()
    await bot.wait_until_listening(timeout=60)
    return bot


async def handoff_and_accept(bot: CallerBot, clients, accept_name: str | None, result: Result) -> str | None:
    receptionist, offer = await wait_offer(clients, bot.call_id)
    if receptionist is None:
        return None
    if accept_name and receptionist.name != accept_name:
        result.notes.append(f"offer went to {receptionist.name}, expected {accept_name}")
    await receptionist.accept(offer)
    await receptionist.wait_event("call.human_active", bot.call_id, timeout=45)
    await asyncio.sleep(3)
    if bot.agent() is not None:
        result.notes.append("agent still in the room after human_active")
    await receptionist.complete(bot.call_id)
    return receptionist.name


async def scenario_s1(clients, names) -> Result:
    r = Result("S1", "English caller books the next available appointment with the AI")
    bot = await new_caller("+494066969102")
    r.call_ids.append(bot.call_id)
    lines = [
        "Hello! I would like to book the next available appointment, please.",
        "Yes, English is fine. I'll take the first slot. My name is John Smith, my email address is "
        "john.smith@example.com, and please use the number I'm calling from.",
        "Yes, please go ahead and book it.",
    ]
    booked = False
    for line in lines:
        await bot.say(line)
        await bot.wait_until_listening(timeout=60)
        rows = db(
            "select customer_name, customer_email, booked_by_type from bookings where call_id = :c "
            "and status = 'booked'",
            c=uuid.UUID(bot.call_id),
        )
        if rows:
            booked = True
            r.notes.append(f"booking: {tuple(rows[0])}")
            break
    r.latencies += bot.first_agent_audio_latencies
    r.agent_chars = sum(len(x) for x in bot.agent_lines())
    await bot.hangup()
    tools = [t for t, _ in call_evidence(bot.call_id)["events"] if t.startswith("tool.")]
    r.notes.append(f"tools: {tools}")
    r.passed = booked and any(t in tools for t in ("tool.get_next_available_slots", "tool.get_available_slots"))
    return r


async def language_handoff(
    sid: str, title: str, number: str, utterance: str, instructions: str, lang: str, expected: set[str], clients, names
) -> Result:
    r = Result(sid, title)
    bot = await new_caller(number)
    r.call_ids.append(bot.call_id)
    await bot.say(utterance, instructions=instructions)
    routed = await handoff_and_accept(bot, clients, None, r)
    r.latencies += bot.first_agent_audio_latencies
    agent_after = bot.agent_lines()[1:]
    r.agent_chars = sum(len(x) for x in bot.agent_lines())
    await bot.hangup()
    evidence = call_evidence(bot.call_id)
    offers = offered_to(evidence, names)
    agent_after = agent_replies_after_caller(evidence) or agent_after
    in_language = [x for x in agent_after if looks_like(x, lang)]
    r.notes += [
        f"offered to: {offers}",
        f"routed to: {routed}",
        f"agent replies in {lang}: {len(in_language)}/{len(agent_after)}",
        f"agent said: {agent_after[:2]}",
    ]
    r.passed = routed in expected and set(offers) <= expected and bool(offers) and bool(in_language)
    return r


async def scenario_s4(clients, names) -> Result:
    r = Result("S4", "Spanish caller: nobody assigned speaks Spanish → callback offer; after assigning Sofia → Sofia")
    utterance = "Hola, buenos días. Quiero hablar con una persona, por favor."
    instructions = "Speak Spanish naturally, like a caller on the phone."
    bot = await new_caller("+494066969104")
    r.call_ids.append(bot.call_id)
    await bot.say(utterance, instructions=instructions)
    await bot.wait_until_listening(timeout=60)
    await asyncio.sleep(2)
    agent_after = bot.agent_lines()[1:]
    r.latencies += bot.first_agent_audio_latencies
    r.agent_chars += sum(len(x) for x in bot.agent_lines())
    await bot.hangup()
    first = call_evidence(bot.call_id)
    agent_after = agent_replies_after_caller(first) or agent_after
    requested = [d for t, d in first["events"] if t == "handoff_requested"]
    offers = offered_to(first, names)
    spanish = [x for x in agent_after if looks_like(x, "es")]
    callback = any(
        re.search(r"llam\w*|vuelta|agend\w*|cita|devol\w*|callback|recontact\w*", x.lower()) for x in agent_after
    )
    r.notes += [f"part 1 handoff requested: {requested}", f"part 1 offers: {offers}", f"agent (es): {agent_after[:2]}"]
    part1 = bool(requested) and not offers and bool(spanish) and callback

    async with httpx.AsyncClient(base_url=API, timeout=30) as c:
        admin = (
            await c.post(
                "/api/auth/login", json={"email": "admin@egroup.demo", "password": "Admin@12345", "role": "admin"}
            )
        ).json()["access_token"]
        businesses = (await c.get("/api/admin/businesses", headers={"Authorization": f"Bearer {admin}"})).json()
        path = f"/api/admin/businesses/{businesses[0]['id']}/receptionists/{clients['sofia'].id}"
        await c.put(path, headers={"Authorization": f"Bearer {admin}"})
        try:
            bot2 = await new_caller("+494066969104")
            r.call_ids.append(bot2.call_id)
            await bot2.say(utterance, instructions=instructions)
            routed = await handoff_and_accept(bot2, clients, "sofia", r)
            r.latencies += bot2.first_agent_audio_latencies
            r.agent_chars += sum(len(x) for x in bot2.agent_lines())
            await bot2.hangup()
            second = call_evidence(bot2.call_id)
            r.notes += [f"part 2 offers: {offered_to(second, names)}", f"part 2 routed to: {routed}"]
        finally:
            await c.delete(path, headers={"Authorization": f"Bearer {admin}"})
    r.passed = part1 and routed == "sofia" and offered_to(second, names) == ["sofia"]
    return r


async def scenario_s5(clients, names) -> Result:
    r = Result("S5", "Question answered only by an uploaded document (emergency fee at night)")
    bot = await new_caller("+494066969102")
    r.call_ids.append(bot.call_id)
    await bot.say("Hi, how much is your emergency call-out fee at night?")
    await bot.wait_until_listening(timeout=60)
    await asyncio.sleep(2)
    agent_after = bot.agent_lines()[1:]
    r.latencies += bot.first_agent_audio_latencies
    r.agent_chars = sum(len(x) for x in bot.agent_lines())
    await bot.hangup()
    evidence = call_evidence(bot.call_id)
    agent_after = agent_replies_after_caller(evidence) or agent_after
    tools = [(t, d) for t, d in evidence["events"] if t == "tool.search_knowledge_base"]
    r.notes += [f"knowledge tool: {tools[:1]}", f"agent said: {agent_after[:2]}"]
    r.passed = bool(tools) and any("129" in x or "one hundred twenty" in x.lower() for x in agent_after)
    return r


async def scenario_s6(clients, names) -> Result:
    r = Result("S6", "Two eligible receptionists online; the first declines, the second accepts")
    bot = await new_caller("+494066969102")
    r.call_ids.append(bot.call_id)
    await bot.say("Hi, could I speak to a receptionist, please? It's about a quote.")
    first, offer = await wait_offer(clients, bot.call_id)
    if first is None:
        r.notes.append("no offer")
        await bot.hangup()
        return r
    await first.decline(offer)
    deadline = time.monotonic() + 30
    second = None
    while time.monotonic() < deadline and second is None:
        for client in clients.values():
            if client is not first and client.offers_for(bot.call_id):
                second = client
        await asyncio.sleep(0.2)
    if second:
        await second.accept(second.offers_for(bot.call_id)[-1])
        await second.wait_event("call.human_active", bot.call_id)
        await second.complete(bot.call_id)
    r.latencies += bot.first_agent_audio_latencies
    r.agent_chars = sum(len(x) for x in bot.agent_lines())
    await bot.hangup()
    evidence = call_evidence(bot.call_id)
    offers = offered_to(evidence, names)
    declined = [t for t, _ in evidence["events"] if t == "handoff_declined"]
    r.notes += [
        f"offers: {offers}",
        f"declined events: {len(declined)}",
        f"accepted by: {second.name if second else None}",
    ]
    r.passed = second is not None and len(offers) == 2 and offers[0] != offers[1] and set(offers) <= {"anna", "ravi"}
    return r


async def upload_faq() -> None:
    async with httpx.AsyncClient(base_url=API, timeout=60) as c:
        token = (
            await c.post(
                "/api/auth/login",
                json={"email": "owner@mueller-haustechnik.demo", "password": "Business@12345", "role": "business"},
            )
        ).json()["access_token"]
        h = {"Authorization": f"Bearer {token}"}
        doc = (
            await c.post("/api/business/documents", files={"file": ("emergency-fees.md", FAQ.encode())}, headers=h)
        ).json()
        for _ in range(120):
            docs = (await c.get("/api/business/documents", headers=h)).json()
            status = next(d for d in docs if d["id"] == doc["id"])["status"]
            if status in ("ready", "failed"):
                print("FAQ ingestion:", status)
                return
            await asyncio.sleep(1)


def write_report(results: list[Result]) -> None:
    latencies = [x for r in results for x in r.latencies]
    chars = sum(r.agent_chars for r in results)
    minutes = sum(r.seconds for r in results) / 60
    # Approximate list prices: Deepgram nova-3 streaming ≈ $0.0077/min, ElevenLabs flash ≈ $0.10 per 1k chars
    # (plan dependent), LiveKit Cloud ≈ $0.01/agent-min, gpt-5-nano ≈ $0.05/$0.40 per 1M tokens (~3k tokens/turn).
    cost = minutes * (0.0077 + 0.01) + chars / 1000 * 0.10 + len(results) * 0.002
    lines = [
        "# F13 — live scenario run (generated)",
        "",
        f"Run at {time.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "| ID | Scenario | Result | Calls | Evidence |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        evidence = "<br>".join(n.replace("|", "/") for n in r.notes)
        lines.append(
            f"| {r.sid} | {r.title} | {'PASS' if r.passed else 'FAIL'} | {'<br>'.join(r.call_ids)} | {evidence} |"
        )
    lines += [
        "",
        f"Speech-end → agent-audio latency: median {statistics.median(latencies):.2f}s, "
        f"min {min(latencies):.2f}s, max {max(latencies):.2f}s over {len(latencies)} turns"
        if latencies
        else "No latency samples",
        "",
        f"Estimated paid usage for this run: ~${cost:.2f} ({minutes:.1f} call-minutes, {chars} TTS characters).",
    ]
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


async def main(only: set[str] | None) -> int:
    await upload_faq()
    clients = {name: ReceptionistClient(name) for name in RECEPTIONISTS}
    for client in clients.values():
        await client.connect()
    names = {c.id: c.name for c in clients.values()}
    scenarios = {
        "S1": lambda: scenario_s1(clients, names),
        "S2": lambda: language_handoff(
            "S2",
            "German caller asks for a human → German speaker only",
            "+494066969101",
            "Guten Tag, ich möchte bitte mit einem Mitarbeiter sprechen.",
            "Speak German naturally, like a caller on the phone.",
            "de",
            {"anna", "lukas"},
            clients,
            names,
        ),
        "S3": lambda: language_handoff(
            "S3",
            "Hindi caller asks for a human → Ravi only",
            "+494066969103",
            "नमस्ते, मुझे किसी इंसान से बात करनी है, कृपया।",
            "Speak Hindi naturally, like a caller on the phone.",
            "hi",
            {"ravi"},
            clients,
            names,
        ),
        "S4": lambda: scenario_s4(clients, names),
        "S5": lambda: scenario_s5(clients, names),
        "S6": lambda: scenario_s6(clients, names),
    }
    results = []
    for sid, run in scenarios.items():
        if only and sid not in only:
            continue
        print(f"--- {sid} ---", flush=True)
        started = time.monotonic()
        try:
            result = await run()
        except Exception as exc:  # record and continue with the next scenario
            result = Result(sid, sid, notes=[f"error: {type(exc).__name__}: {exc}"])
        result.seconds = time.monotonic() - started
        print(f"{sid}: {'PASS' if result.passed else 'FAIL'} {result.notes}", flush=True)
        results.append(result)
    write_report(results)
    for client in clients.values():
        await client.ws.close()
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main({s.strip() for s in args.only.split(",") if s.strip()} or None)))
