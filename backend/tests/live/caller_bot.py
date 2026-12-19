"""A scripted phone caller for live voice tests.

Starts a simulated call through the API, joins the LiveKit room as the customer and speaks real audio
(OpenAI gpt-4o-mini-tts, cached on disk) turn by turn, waiting for the AI agent to finish speaking in between.
Agent and caller transcriptions published by LiveKit Agents are collected for assertions.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import numpy as np
from livekit import rtc

from app.config import DEFAULT_SECRETS_FILE, parse_secrets_file

AUDIO_CACHE = Path(__file__).parent / "audio_cache"
TTS_RATE = 24_000  # gpt-4o-mini-tts "pcm" = 24 kHz, 16-bit, mono
FRAME_MS = 20


def _openai_key() -> str:
    return parse_secrets_file(DEFAULT_SECRETS_FILE)["OPENAI_API_KEY"]


async def synthesize(text: str, voice: str = "alloy", instructions: str = "") -> bytes:
    """Raw 24 kHz PCM for `text`, cached by content so repeated runs cost nothing."""
    AUDIO_CACHE.mkdir(exist_ok=True)
    key = hashlib.sha256(f"{voice}|{instructions}|{text}".encode()).hexdigest()[:24]
    path = AUDIO_CACHE / f"{key}.pcm"
    if path.exists():
        return path.read_bytes()
    async with httpx.AsyncClient(timeout=120) as client:
        response = await client.post(
            "https://api.openai.com/v1/audio/speech",
            headers={"Authorization": f"Bearer {_openai_key()}"},
            json={
                "model": "gpt-4o-mini-tts",
                "voice": voice,
                "input": text,
                "response_format": "pcm",
                "instructions": instructions or "Speak naturally, like a caller on the phone.",
            },
        )
        response.raise_for_status()
        pcm = response.content
    path.write_bytes(pcm)
    return pcm


@dataclass
class Transcript:
    speaker: str  # identity of the participant whose speech was transcribed
    text: str
    at: float


@dataclass
class CallerBot:
    api_base: str
    customer_number: str
    business_number: str
    started: dict = field(default_factory=dict)
    transcripts: list[Transcript] = field(default_factory=list)
    agent_states: list[tuple[float, str]] = field(default_factory=list)
    room: rtc.Room | None = None
    _source: rtc.AudioSource | None = None
    _speech_ended_at: float | None = None
    first_agent_audio_latencies: list[float] = field(default_factory=list)
    agent_identity: str | None = None

    @property
    def call_id(self) -> str:
        return self.started["callId"]

    async def start(self) -> None:
        async with httpx.AsyncClient(base_url=self.api_base, timeout=30) as c:
            r = await c.post(
                "/api/calls/start",
                json={"customerPhoneNumber": self.customer_number, "businessPhoneNumber": self.business_number},
            )
            r.raise_for_status()
            self.started = r.json()
        self.room = rtc.Room()

        def on_attributes(changed: dict, participant: rtc.Participant) -> None:
            state = changed.get("lk.agent.state")
            if state:
                now = time.monotonic()
                self.agent_states.append((now, state))
                if state == "speaking" and self._speech_ended_at is not None:
                    self.first_agent_audio_latencies.append(now - self._speech_ended_at)
                    self._speech_ended_at = None

        self.room.on("participant_attributes_changed", on_attributes)

        async def read_transcription(reader: rtc.TextStreamReader, identity: str) -> None:
            text = await reader.read_all()
            if text.strip():
                self.transcripts.append(Transcript(identity, text.strip(), time.monotonic()))

        self.room.register_text_stream_handler(
            "lk.transcription", lambda reader, identity: asyncio.create_task(read_transcription(reader, identity))
        )
        await self.room.connect(self.started["serverUrl"], self.started["participantToken"])
        self._source = rtc.AudioSource(TTS_RATE, 1)
        track = rtc.LocalAudioTrack.create_audio_track("microphone", self._source)
        await self.room.local_participant.publish_track(
            track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
        )

    def agent(self) -> rtc.RemoteParticipant | None:
        if not self.room:
            return None
        return next(
            (p for p in self.room.remote_participants.values() if p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT),
            None,
        )

    def agent_state(self) -> str | None:
        agent = self.agent()
        return agent.attributes.get("lk.agent.state") if agent else None

    async def wait_for_agent(self, timeout: float = 30) -> None:
        deadline = time.monotonic() + timeout
        while self.agent() is None:
            if time.monotonic() > deadline:
                raise TimeoutError("agent did not join the room")
            await asyncio.sleep(0.2)
        self.agent_identity = self.agent().identity  # remembered: the agent leaves the room after a handoff

    async def wait_until_listening(self, timeout: float = 45, settle: float = 1.2) -> None:
        """Wait until the agent has finished speaking (state 'listening' for `settle` seconds)."""
        deadline = time.monotonic() + timeout
        quiet_since = None
        while time.monotonic() < deadline:
            if self.agent_state() == "listening":
                quiet_since = quiet_since or time.monotonic()
                if time.monotonic() - quiet_since >= settle:
                    return
            else:
                quiet_since = None
            await asyncio.sleep(0.1)
        raise TimeoutError(f"agent still busy (state={self.agent_state()})")

    async def wait_for_reply(self, seen: int, timeout: float = 45) -> None:
        """Wait for an agent line beyond the first `seen`, then for it to finish speaking.

        `wait_until_listening` alone can return before the reply starts: the agent stays 'listening' while it
        decides the caller's turn has ended, which with a real LLM can exceed the settle time.
        """
        deadline = time.monotonic() + timeout
        while len(self.agent_lines()) <= seen:
            if time.monotonic() > deadline:
                raise TimeoutError("agent did not reply")
            await asyncio.sleep(0.1)
        await self.wait_until_listening(timeout=max(deadline - time.monotonic(), 5))

    async def _push(self, pcm: bytes) -> None:
        samples = np.frombuffer(pcm, dtype=np.int16)
        per_frame = TTS_RATE * FRAME_MS // 1000
        for start in range(0, len(samples), per_frame):
            chunk = samples[start : start + per_frame]
            if len(chunk) < per_frame:
                chunk = np.pad(chunk, (0, per_frame - len(chunk)))
            frame = rtc.AudioFrame(chunk.tobytes(), TTS_RATE, 1, per_frame)
            await self._source.capture_frame(frame)

    async def say(self, text: str, voice: str = "alloy", instructions: str = "") -> None:
        pcm = await synthesize(text, voice, instructions)
        await self._push(pcm)
        self._speech_ended_at = time.monotonic()
        await self._push(b"\x00\x00" * int(TTS_RATE * 1.5))  # trailing silence ends the turn

    def agent_lines(self) -> list[str]:
        identity = self.agent_identity or (self.agent().identity if self.agent() else None)
        return [t.text for t in self.transcripts if identity and t.speaker == identity]

    def caller_lines(self) -> list[str]:
        mine = self.room.local_participant.identity if self.room else None
        return [t.text for t in self.transcripts if t.speaker == mine]

    async def hangup(self) -> None:
        if self.started:
            async with httpx.AsyncClient(base_url=self.api_base, timeout=30) as c:
                await c.post(
                    f"/api/calls/{self.call_id}/hangup", headers={"X-Call-Token": self.started["customerAccessToken"]}
                )
        if self.room:
            await self.room.disconnect()
