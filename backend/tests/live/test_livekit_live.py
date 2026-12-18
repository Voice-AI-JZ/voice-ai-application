"""Real LiveKit Cloud round trip. `uv run pytest tests/live/test_livekit_live.py -m livekit -s`."""

from __future__ import annotations

import asyncio

import pytest
from livekit import api, rtc

from app.config import get_settings
from app.services.livekit_service import RoomService

pytestmark = [pytest.mark.livekit, pytest.mark.usefixtures("seeded")]


async def _participants(room_name: str) -> list:
    s = get_settings()
    client = api.LiveKitAPI(
        s.livekit_url.replace("wss://", "https://"), s.secret("livekit_api_key"), s.secret("livekit_api_secret")
    )
    try:
        return list((await client.room.list_participants(api.ListParticipantsRequest(room=room_name))).participants)
    except api.TwirpError:
        return []
    finally:
        await client.aclose()


async def test_customer_joins_publishes_audio_and_hangup_deletes_room(client, app) -> None:
    app.state.room_service = RoomService(get_settings())  # real LiveKit for this test
    for key in await app.state.redis.keys("ratelimit:callstart:*"):
        await app.state.redis.delete(key)
    started = (
        await client.post(
            "/api/calls/start", json={"customerPhoneNumber": "+494066969102", "businessPhoneNumber": "+493023125100"}
        )
    ).json()
    room = rtc.Room()
    await room.connect(started["serverUrl"], started["participantToken"])
    source = rtc.AudioSource(48000, 1)
    track = rtc.LocalAudioTrack.create_audio_track("microphone", source)
    await room.local_participant.publish_track(track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
    try:
        participants = []
        for _ in range(20):
            participants = await _participants(started["roomName"])
            if participants and participants[0].tracks:
                break
            await asyncio.sleep(0.5)
        customer = next(p for p in participants if p.identity == f"customer-{started['callId']}")
        print("participant:", customer.identity, "tracks:", [(t.type, t.source) for t in customer.tracks])
        assert any(t.type == 0 for t in customer.tracks)  # TrackType.AUDIO
    finally:
        r = await client.post(
            f"/api/calls/{started['callId']}/hangup", headers={"X-Call-Token": started["customerAccessToken"]}
        )
        assert r.status_code == 200
        await asyncio.sleep(1)
        await room.disconnect()
    assert await _participants(started["roomName"]) == []
