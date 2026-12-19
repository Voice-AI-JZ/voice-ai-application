"""AC-10.8 live voice smoke test against a running stack with the voice worker:

    uv run python -m app.scripts.devstack --e2e --voice        # in one terminal
    uv run python -m tests.live.voice_smoke                     # in another

Real LiveKit + Deepgram (STT) + ElevenLabs (TTS); the LLM is whatever the stack runs (scripted mock in --e2e).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid

import sqlalchemy as sa

from app.config import to_sync_database_url
from tests.live.caller_bot import CallerBot

E2E_DB = "postgresql://voiceai:voiceai@127.0.0.1:55432/voiceai_e2e"


def transcript_rows(call_id: str, db_url: str) -> list[tuple[int, str, str]]:
    engine = sa.create_engine(to_sync_database_url(db_url))
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text("select seq, speaker, text from call_transcript_entries where call_id = :c order by seq"),
            {"c": uuid.UUID(call_id)},
        ).all()
        status = conn.execute(sa.text("select status from calls where id = :c"), {"c": uuid.UUID(call_id)}).scalar()
    engine.dispose()
    print("call status:", status)
    return [tuple(r) for r in rows]


async def main(api: str, db_url: str) -> int:
    bot = CallerBot(api, "+494066969102", "+493023125100")
    await bot.start()
    try:
        await bot.wait_for_agent()
        print("agent joined:", bot.agent().identity)
        await bot.wait_until_listening()  # greeting played
        print("greeting:", bot.agent_lines())
        seen = len(bot.agent_lines())
        await bot.say("Hello, I would like to book an appointment please.")
        await bot.wait_for_reply(seen)
        print("caller (Deepgram):", bot.caller_lines())
        print("agent (spoken via ElevenLabs):", bot.agent_lines())
        print("latency speech-end -> agent speaking:", [round(x, 2) for x in bot.first_agent_audio_latencies])
    finally:
        await bot.hangup()
    await asyncio.sleep(1.5)
    rows = transcript_rows(bot.call_id, db_url)
    for row in rows:
        print("  db:", row)
    agent_rows = [r for r in rows if r[1] == "agent"]
    ok = len(agent_rows) >= 2 and any(
        "appointment" in r[2].lower() for r in rows if r[1] == "customer"
    )  # greeting + reply
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--db", default=E2E_DB)
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.api, args.db)))
