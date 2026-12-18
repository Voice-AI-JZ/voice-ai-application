"""LiveKit access tokens (with explicit agent dispatch) and server-side room management."""

from __future__ import annotations

import json
import logging
from datetime import timedelta

from livekit import api

from app.config import Settings

logger = logging.getLogger(__name__)


class LiveKitNotConfigured(RuntimeError):
    pass


def _credentials(settings: Settings) -> tuple[str, str, str]:
    url, key, secret = settings.livekit_url, settings.secret("livekit_api_key"), settings.secret("livekit_api_secret")
    if not (url and key and secret):
        raise LiveKitNotConfigured("LIVEKIT_URL / LIVEKIT_API_KEY / LIVEKIT_API_SECRET are not configured")
    return url, key, secret


ROOM_PREFIX = "call-"


def room_name_for(call_id: str) -> str:
    return f"{ROOM_PREFIX}{call_id}"


def customer_identity(call_id: str) -> str:
    return f"customer-{call_id}"


def receptionist_identity(receptionist_id: str) -> str:
    return f"receptionist-{receptionist_id}"


def customer_token(
    settings: Settings, *, call_id: str, room_name: str, display_name: str, trace: dict[str, str] | None = None
) -> str:
    """Join/publish/subscribe for this room only; joining dispatches the voice agent with the call id (and the
    call-start trace context, so the voice job can link its trace to the API's)."""
    _, key, secret = _credentials(settings)
    metadata: dict = {"call_id": call_id}
    if trace:
        metadata["trace"] = trace
    return (
        api.AccessToken(key, secret)
        .with_identity(customer_identity(call_id))
        .with_name(display_name)
        .with_ttl(timedelta(hours=1))
        .with_grants(
            api.VideoGrants(room_join=True, room=room_name, can_publish=True, can_subscribe=True, can_publish_data=True)
        )
        .with_room_config(
            api.RoomConfiguration(
                agents=[api.RoomAgentDispatch(agent_name=settings.agent_name, metadata=json.dumps(metadata))]
            )
        )
        .to_jwt()
    )


def receptionist_token(settings: Settings, *, receptionist_id: str, name: str, room_name: str) -> str:
    _, key, secret = _credentials(settings)
    return (
        api.AccessToken(key, secret)
        .with_identity(receptionist_identity(receptionist_id))
        .with_name(name)
        .with_ttl(timedelta(hours=2))
        .with_attributes({"role": "receptionist"})
        .with_grants(
            api.VideoGrants(room_join=True, room=room_name, can_publish=True, can_subscribe=True, can_publish_data=True)
        )
        .to_jwt()
    )


class RoomService:
    """Thin async wrapper so tests can substitute a fake."""

    def __init__(self, settings: Settings):
        self._settings = settings

    def _client(self) -> api.LiveKitAPI:
        url, key, secret = _credentials(self._settings)
        return api.LiveKitAPI(
            url=url.replace("wss://", "https://").replace("ws://", "http://"), api_key=key, api_secret=secret
        )

    async def participant_identities(self, room_name: str) -> set[str]:
        client = self._client()
        try:
            resp = await client.room.list_participants(api.ListParticipantsRequest(room=room_name))
            return {p.identity for p in resp.participants}
        except api.TwirpError as exc:
            if exc.code == "not_found":
                return set()
            raise
        finally:
            await client.aclose()

    async def delete_room(self, room_name: str) -> None:
        client = self._client()
        try:
            await client.room.delete_room(api.DeleteRoomRequest(room=room_name))
        except Exception as exc:  # best effort: the room may already be gone
            logger.info("delete_room(%s) ignored: %s", room_name, exc)
        finally:
            await client.aclose()
