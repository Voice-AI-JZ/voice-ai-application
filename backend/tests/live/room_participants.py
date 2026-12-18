"""Print the participants of a LiveKit room as JSON (used by Playwright to verify calls server-side).

python -m tests.live.room_participants call-<id>
"""

from __future__ import annotations

import asyncio
import json
import sys

from livekit import api

from app.config import get_settings


async def main(room_name: str) -> None:
    s = get_settings()
    client = api.LiveKitAPI(
        s.livekit_url.replace("wss://", "https://"), s.secret("livekit_api_key"), s.secret("livekit_api_secret")
    )
    try:
        resp = await client.room.list_participants(api.ListParticipantsRequest(room=room_name))
        out = [
            {
                "identity": p.identity,
                "name": p.name,
                "kind": int(p.kind),
                "tracks": [{"type": int(t.type), "source": int(t.source), "muted": t.muted} for t in p.tracks],
            }
            for p in resp.participants
        ]
    except api.TwirpError:
        out = []
    finally:
        await client.aclose()
    print(json.dumps(out))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
