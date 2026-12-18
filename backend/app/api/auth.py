from __future__ import annotations

import hashlib
from functools import lru_cache

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.deps import CurrentUser, RedisDep, SessionDep, SettingsDep
from app.models.identity import Business, User, UserRole
from app.security import create_access_token, hash_password, verify_password
from app.telemetry import metrics as tm

router = APIRouter(prefix="/api/auth", tags=["auth"])

INVALID_CREDENTIALS = "Invalid credentials"


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)
    role: UserRole


class UserOut(BaseModel):
    id: str
    email: str
    role: UserRole
    full_name: str
    business_id: str | None = None
    business_name: str | None = None
    languages: list[str] | None = None


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return hash_password("timing-equaliser-not-a-real-password")


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _failure_key(email: str, ip: str) -> str:
    digest = hashlib.sha256(f"{email}|{ip}".encode()).hexdigest()[:32]
    return f"loginfail:{digest}"


async def load_user_out(session, user: User) -> UserOut:
    out = UserOut(id=str(user.id), email=user.email, role=user.role, full_name=user.full_name)
    if user.role == UserRole.business:
        business = await session.scalar(select(Business).where(Business.owner_user_id == user.id))
        if business is not None:
            out.business_id = str(business.id)
            out.business_name = business.name
    elif user.role == UserRole.receptionist:
        refreshed = await session.scalar(
            select(User).where(User.id == user.id).options(selectinload(User.receptionist_profile))
        )
        if refreshed and refreshed.receptionist_profile:
            out.languages = list(refreshed.receptionist_profile.languages)
    return out


@router.post("/login", response_model=LoginResponse)
async def login(
    body: LoginRequest, request: Request, session: SessionDep, redis: RedisDep, settings: SettingsDep
) -> LoginResponse:
    email = body.email.strip().lower()
    key = _failure_key(email, _client_ip(request))

    failures = int(await redis.get(key) or 0)

    def count(result: str) -> None:
        # The role comes from the request body, but it is an enum: bounded, and the identity never becomes a label.
        tm.auth_logins.add(1, {"role": body.role.value, "result": result})

    if failures >= settings.login_max_failures:
        count("locked_out")
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many failed attempts, try again later")

    user = await session.scalar(select(User).where(User.email == email))
    # Always run one Argon2 verification so response time does not reveal whether the email exists.
    password_ok = verify_password(user.password_hash if user else _dummy_hash(), body.password)
    valid = user is not None and user.is_active and user.role == body.role and password_ok
    if not valid:
        async with redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, settings.login_window_s, nx=True)
            failures, _ = await pipe.execute()
        # Decide on the counter's own result: a burst of parallel attempts cannot all slip past the pre-check.
        if int(failures) > settings.login_max_failures:
            count("locked_out")
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many failed attempts, try again later")
        count("invalid")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=INVALID_CREDENTIALS)

    await redis.delete(key)
    token = create_access_token(
        settings, user_id=str(user.id), role=user.role.value, password_changed_at=user.password_changed_at
    )
    count("ok")
    return LoginResponse(access_token=token, user=await load_user_out(session, user))


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser, session: SessionDep) -> UserOut:
    return await load_user_out(session, user)
