"""LiveKit webhooks: the backend's view of who is actually in a call's room.

The voice job watches the room only while the AI is on the call. Once it has handed over (or if it crashes), these
events are the only way to learn that a caller, receptionist or agent dropped out, so the call can be ended or routed
instead of staying "active" until a TTL expires.

Configure in LiveKit Cloud: Settings → Webhooks → `https://<api-domain>/webhooks/livekit`, signed with the project
API key the backend uses. Deliveries are retried and may arrive twice or out of order: every event is verified
(signed JWT over the body), de-duplicated by id, and judged against the current call state, never replayed blindly.
"""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, HTTPException, Request, status
from livekit import api
from livekit.protocol import models
from opentelemetry import trace

from app.errors import NotFound
from app.services import calls as call_service
from app.services.handoff import HandoffService
from app.services.livekit_service import ROOM_PREFIX
from app.telemetry import metrics as tm

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

EVENT_DEDUPE_TTL_S = 3600
HANDLED_EVENTS = {"participant_joined", "participant_left", "room_finished"}


def _receiver(settings) -> api.WebhookReceiver:
    key, secret = settings.secret("livekit_api_key"), settings.secret("livekit_api_secret")
    if not (key and secret):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="LiveKit is not configured")
    return api.WebhookReceiver(api.TokenVerifier(key, secret))


def call_id_from_room(room_name: str | None) -> uuid.UUID | None:
    if not room_name or not room_name.startswith(ROOM_PREFIX):
        return None
    try:
        return uuid.UUID(room_name[len(ROOM_PREFIX) :])
    except ValueError:
        return None


def participant_role(participant: models.ParticipantInfo | None) -> str | None:
    """customer | receptionist | agent, or None for anything else (egress, unknown identities)."""
    if participant is None or not participant.identity:
        return None
    if participant.kind == models.ParticipantInfo.Kind.AGENT or participant.identity.startswith("agent-"):
        return "agent"
    for role in ("customer", "receptionist"):
        if participant.identity.startswith(f"{role}-"):
            return role
    return None


async def handle_event(app_state, event) -> str:
    """Apply one verified event. Returns a short description of what was done (for logs and tests)."""
    call_id = call_id_from_room(event.room.name if event.HasField("room") else None)
    if call_id is None:
        return "ignored: not a call room"
    if event.event == "room_finished":
        try:
            ended = await call_service.end_call(app_state, call_id, "room_closed")
        except NotFound:
            return "ignored: unknown call"
        return "ended: room_closed" if ended else "noop: already ended"

    participant = event.participant if event.HasField("participant") else None
    role = participant_role(participant)
    if role is None:
        return "ignored: unknown participant"
    handoff = HandoffService(app_state)
    if event.event == "participant_joined":
        await handoff.participant_joined(str(call_id), role, participant.identity)
        return f"recorded: {role} joined"
    if role == "customer":
        try:
            ended = await call_service.end_call(app_state, call_id, "customer_disconnected")
        except NotFound:
            return "ignored: unknown call"
        return "ended: customer_disconnected" if ended else "noop: already ended"
    await handoff.participant_left(str(call_id), role, participant.identity)
    return f"scheduled: {role} left"


@router.post("/livekit")
async def livekit_webhook(request: Request) -> dict:
    settings = request.app.state.settings
    body = (await request.body()).decode("utf-8", errors="replace")
    try:
        event = _receiver(settings).receive(body, request.headers.get("Authorization", ""))
    except HTTPException:
        raise
    except Exception as exc:  # bad signature, hash mismatch, malformed body
        logger.warning("Rejected LiveKit webhook: %s", exc)
        tm.webhooks_livekit.add(1, {"event": "unknown", "result": "rejected"})
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook signature") from None

    span = trace.get_current_span()
    room_name = event.room.name if event.HasField("room") else None
    span.set_attribute("livekit.event", event.event)
    if (call_id := call_id_from_room(room_name)) is not None:
        span.set_attribute("call_id", str(call_id))
    if event.event not in HANDLED_EVENTS:
        tm.webhooks_livekit.add(1, {"event": event.event, "result": "ignored"})
        return {"handled": False, "result": "ignored: event type"}
    if event.id and not await request.app.state.redis.set(
        f"webhook:livekit:{event.id}", "1", nx=True, ex=EVENT_DEDUPE_TTL_S
    ):
        tm.webhooks_livekit.add(1, {"event": event.event, "result": "duplicate"})
        return {"handled": False, "result": "duplicate"}

    result = await handle_event(request.app.state, event)
    span.set_attribute("webhook.result", result)
    tm.webhooks_livekit.add(1, {"event": event.event, "result": result.split(":", 1)[0]})
    logger.info("LiveKit %s in %s: %s", event.event, room_name or "?", result)
    return {"handled": True, "result": result}
