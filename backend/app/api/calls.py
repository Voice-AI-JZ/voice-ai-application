from __future__ import annotations

import uuid

from fastapi import APIRouter, Header, HTTPException, Request, status
from pydantic import BaseModel, field_validator
from sqlalchemy import select

from app.deps import RedisDep, SessionDep, SettingsDep
from app.models.calls import Call
from app.models.identity import Business, BusinessPhoneNumber, User
from app.realtime.channels import call_key
from app.security import constant_time_equals
from app.services import calls as call_service
from app.telemetry import metrics as tm
from app.validation import normalize_phone, validate_phone

router = APIRouter(tags=["calls"])

# Dummy callers in the Bundesnetzagentur film/TV range 040 66969 xxx (never real subscribers).
SIMULATED_CALLERS = [
    ("+494066969101", "Caller speaks German"),
    ("+494066969102", "Caller speaks English"),
    ("+494066969103", "Caller speaks Hindi"),
    ("+494066969104", "Caller speaks Spanish"),
]


class SimulatedLine(BaseModel):
    id: str
    customerPhoneNumber: str
    customerLabel: str
    businessPhoneNumber: str
    businessName: str
    businessNumberLabel: str


@router.get("/api/simulation/lines", response_model=list[SimulatedLine])
async def simulation_lines(session: SessionDep) -> list[SimulatedLine]:
    """Every registered business number × each dummy caller."""
    rows = await session.execute(
        select(BusinessPhoneNumber, Business.name)
        .join(Business, Business.id == BusinessPhoneNumber.business_id)
        .order_by(Business.name, BusinessPhoneNumber.created_at)
    )
    lines = []
    for number, business_name in rows:
        for caller, label in SIMULATED_CALLERS:
            lines.append(
                SimulatedLine(
                    id=f"{caller}>{number.e164}",
                    customerPhoneNumber=caller,
                    customerLabel=label,
                    businessPhoneNumber=number.e164,
                    businessName=business_name,
                    businessNumberLabel=number.label,
                )
            )
    return lines


class StartCallRequest(BaseModel):
    customerPhoneNumber: str
    businessPhoneNumber: str

    @field_validator("customerPhoneNumber")
    @classmethod
    def _customer(cls, v: str) -> str:
        return validate_phone(v)

    @field_validator("businessPhoneNumber")
    @classmethod
    def _business(cls, v: str) -> str:
        return normalize_phone(v)


async def _bump(redis, key: str) -> int:
    """INCR and set the window TTL in one transaction, so a crash between them can never leave a counter that
    blocks its key forever."""
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, 60, nx=True)
        count, _ = await pipe.execute()
    return int(count)


async def _rate_limit(redis, request: Request, settings) -> None:
    ip = request.client.host if request.client else "unknown"
    if await _bump(redis, f"ratelimit:callstart:{ip}") > settings.call_start_limit_per_ip_per_minute:
        tm.calls_start_failed.add(1, {"reason": "rate_limited_ip"})
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many calls started, wait a minute")
    # Each call costs real speech/LLM minutes and the per-IP key trusts proxy headers: cap the total as well.
    if await _bump(redis, "ratelimit:callstart:global") > settings.call_start_limit_global_per_minute:
        tm.calls_start_failed.add(1, {"reason": "rate_limited_global"})
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail="The lines are busy, please try again shortly")


@router.post("/api/calls/start", status_code=status.HTTP_201_CREATED)
async def start_call(
    body: StartCallRequest, request: Request, session: SessionDep, redis: RedisDep, settings: SettingsDep
) -> dict:
    await _rate_limit(redis, request, settings)
    return await call_service.start_call(
        session, redis, settings, customer_number=body.customerPhoneNumber, business_number=body.businessPhoneNumber
    )


async def _call_for_customer(session, call_id: uuid.UUID, token: str | None) -> Call:
    call = await session.get(Call, call_id)
    if call is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Call not found")
    if not token or not constant_time_equals(call_service.hash_token(token), call.customer_token_hash):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Invalid call token")
    return call


@router.get("/api/calls/{call_id}/status")
async def call_status(
    call_id: uuid.UUID, session: SessionDep, redis: RedisDep, x_call_token: str | None = Header(default=None)
) -> dict:
    """Polled by the caller's browser (it has no WebSocket): live state from Redis, receptionist name from Postgres."""
    call = await _call_for_customer(session, call_id, x_call_token)
    live = await redis.hgetall(call_key(str(call_id)))
    state = live.get("state") or call.status
    receptionist_name = None
    if call.assigned_receptionist_id and state in ("joining", "human_connecting", "human_active"):
        receptionist_name = await session.scalar(select(User.full_name).where(User.id == call.assigned_receptionist_id))
    end_reason = (live.get("end_reason") or call.end_reason) if state == "ended" else None
    return {"state": state, "receptionist_name": receptionist_name, "end_reason": end_reason}


@router.post("/api/calls/{call_id}/hangup")
async def hangup(
    call_id: uuid.UUID, request: Request, session: SessionDep, x_call_token: str | None = Header(default=None)
) -> dict:
    await _call_for_customer(session, call_id, x_call_token)
    await session.close()
    ended = await call_service.end_call(request.app.state, call_id, "customer_hangup")
    return {"call_id": str(call_id), "status": "ended", "already_ended": not ended}
