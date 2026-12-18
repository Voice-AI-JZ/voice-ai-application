"""Receptionist-facing call endpoints: accept / decline / ready / complete, call context and current call."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select

from app.api.receptionist import is_assigned
from app.deps import ReceptionistUser, RedisDep, SessionDep
from app.models.calls import Call, CallState, CallTranscriptEntry
from app.models.identity import Business
from app.realtime.channels import busy_key, call_key
from app.services import calls as call_service
from app.services import livekit_service
from app.services.handoff import HandoffService
from app.telemetry import metrics as tm

router = APIRouter(prefix="/api", tags=["handoff"])

ACTIVE_STATES = (CallState.joining.value, CallState.human_connecting.value, CallState.human_active.value)


class HandoffBody(BaseModel):
    handoff_id: str


def _service(request: Request) -> HandoffService:
    return HandoffService(request.app.state)


async def call_context(session, call: Call, redis) -> dict:
    live = await redis.hgetall(call_key(str(call.id)))
    business = await session.get(Business, call.business_id)
    entries = (
        await session.scalars(
            select(CallTranscriptEntry).where(CallTranscriptEntry.call_id == call.id).order_by(CallTranscriptEntry.seq)
        )
    ).all()
    return {
        "call_id": str(call.id),
        "business_id": str(call.business_id),
        "business_name": business.name if business else "",
        "state": live.get("state") or call.status,
        "handoff_id": live.get("handoff_id"),
        "room_name": call.room_name,
        "customer_phone_number": call.customer_phone_number,
        "preferred_language": call.preferred_language,
        "customer_name": call.customer_name,
        "customer_email": call.customer_email,
        "customer_phone": call.customer_phone or call.customer_phone_number,
        "customer_concern": call.customer_concern,
        "handoff_reason": call.handoff_reason,
        "started_at": call.started_at.isoformat(),
        "transcript": [
            {
                "seq": e.seq,
                "speaker": e.speaker,
                "text": e.text,
                "language": e.language,
                "created_at": e.created_at.isoformat(),
            }
            for e in entries
        ],
    }


async def _load_for_receptionist(session, redis, call_id: uuid.UUID, user) -> Call:
    call = await session.get(Call, call_id)
    if call is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Call not found")
    live_receptionist = await redis.hget(call_key(str(call_id)), "receptionist_id")
    allowed = str(call.assigned_receptionist_id or "") == str(user.id) or live_receptionist == str(user.id)
    if not allowed and not await is_assigned(session, user, call.business_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Not your call")
    return call


@router.post("/calls/{call_id}/accept")
async def accept(
    call_id: uuid.UUID,
    body: HandoffBody,
    request: Request,
    user: ReceptionistUser,
    session: SessionDep,
    redis: RedisDep,
) -> dict:
    result = await _service(request).accept(str(call_id), body.handoff_id, str(user.id))
    if result == 0:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This call offer is no longer available")
    call = await session.get(Call, call_id)
    await session.refresh(call)
    settings = request.app.state.settings
    return {
        "roomName": call.room_name,
        "serverUrl": settings.livekit_url,
        "participantToken": livekit_service.receptionist_token(
            settings, receptionist_id=str(user.id), name=user.full_name, room_name=call.room_name
        ),
        "context": await call_context(session, call, redis),
    }


@router.post("/calls/{call_id}/decline")
async def decline(call_id: uuid.UUID, body: HandoffBody, request: Request, user: ReceptionistUser) -> dict:
    released = await _service(request).decline(str(call_id), body.handoff_id, str(user.id))
    return {"declined": bool(released)}


@router.post("/calls/{call_id}/receptionist-ready")
async def receptionist_ready(
    call_id: uuid.UUID,
    body: HandoffBody,
    request: Request,
    user: ReceptionistUser,
    session: SessionDep,
    redis: RedisDep,
) -> dict:
    live = await redis.hgetall(call_key(str(call_id)))
    if live.get("receptionist_id") != str(user.id) or live.get("handoff_id") != body.handoff_id:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This call is not assigned to you")
    if live.get("state") not in ("joining", "human_connecting", "human_active"):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="The call is not waiting for you")
    # A button click is not proof: the receptionist must actually be in the LiveKit room. The participant_joined
    # webhook records that in the call hash; without it (webhooks not configured) ask LiveKit directly.
    identity = livekit_service.receptionist_identity(str(user.id))
    if live.get("receptionist_in_room") != identity:
        identities = await request.app.state.room_service.participant_identities(live["room_name"])
        if identity not in identities:
            # The dashboard says "ready" but LiveKit does not see the receptionist: browser, microphone or network.
            tm.handoff_rejected.add(1, {"transition": "receptionist_not_in_room"})
            raise HTTPException(status.HTTP_409_CONFLICT, detail="Receptionist is not connected to the call yet")
    result = await _service(request).receptionist_ready(str(call_id), body.handoff_id, str(user.id))
    if result == 0:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="The call is not waiting for you")
    return {"state": (await redis.hget(call_key(str(call_id)), "state"))}


@router.post("/calls/{call_id}/complete")
async def complete(
    call_id: uuid.UUID, request: Request, user: ReceptionistUser, session: SessionDep, redis: RedisDep
) -> dict:
    call = await session.get(Call, call_id)
    if call is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Call not found")
    # Redis is the live truth; the Postgres mirror may lag behind by one failed write.
    live_receptionist = await redis.hget(call_key(str(call_id)), "receptionist_id")
    if str(user.id) not in (str(call.assigned_receptionist_id or ""), live_receptionist):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Not your call")
    await session.close()
    ended = await call_service.end_call(request.app.state, call_id, "completed_by_receptionist")
    return {"call_id": str(call_id), "status": "ended", "already_ended": not ended}


@router.get("/calls/{call_id}/context")
async def get_context(call_id: uuid.UUID, user: ReceptionistUser, session: SessionDep, redis: RedisDep) -> dict:
    call = await _load_for_receptionist(session, redis, call_id, user)
    return await call_context(session, call, redis)


@router.get("/receptionist/current-call")
async def current_call(request: Request, user: ReceptionistUser, session: SessionDep, redis: RedisDep) -> dict:
    """Lets a reloaded dashboard recover an offered or active call."""
    busy = await redis.get(busy_key(str(user.id)))
    if not busy:
        return {"call": None}
    call_id, handoff_id = busy.split(":", 1)
    live = await redis.hgetall(call_key(call_id))
    if live.get("receptionist_id") != str(user.id) or live.get("state") in (None, "ended", "ai_active"):
        return {"call": None}
    call = await session.get(Call, uuid.UUID(call_id))
    if call is None:
        return {"call": None}
    context = await call_context(session, call, redis)
    response: dict = {"call": context}
    if live.get("state") in ACTIVE_STATES:
        settings = request.app.state.settings
        response["participantToken"] = livekit_service.receptionist_token(
            settings, receptionist_id=str(user.id), name=user.full_name, room_name=call.room_name
        )
        response["serverUrl"] = settings.livekit_url
    else:
        response["offer"] = {
            "type": "handoff.offered",
            "call_id": call_id,
            "handoff_id": handoff_id,
            "business_id": context["business_id"],
            "business_name": context["business_name"],
            "preferred_language": live.get("preferred_language") or None,
            "customer_concern": live.get("customer_concern") or None,
            "reason": live.get("handoff_reason") or None,
            "customer_phone_number": call.customer_phone_number,
            "offer_expires_at": _iso(live.get("offer_deadline")),
        }
    return response


def _iso(epoch: str | None) -> str | None:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(float(epoch), UTC).isoformat() if epoch else None
