from __future__ import annotations

import uuid
from datetime import date, time
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.deps import BusinessUser, RedisDep, SessionDep
from app.errors import Conflict, NotFound
from app.models.identity import Business, BusinessPhoneNumber
from app.services import booking as booking_service
from app.services.booking import SlotView
from app.validation import validate_languages, validate_phone

router = APIRouter(prefix="/api/business", tags=["business"])


async def current_business(user: BusinessUser, session: SessionDep) -> Business:
    business = await session.scalar(select(Business).where(Business.owner_user_id == user.id))
    if business is None:
        raise NotFound("No business is linked to this account")
    return business


CurrentBusiness = Annotated[Business, Depends(current_business)]


class ProfileOut(BaseModel):
    id: str
    name: str
    description: str
    address: str
    opening_hours: str
    services: str
    timezone: str
    customer_languages: list[str]


class ProfileUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    description: str = Field(default="", max_length=4000)
    address: str = Field(default="", max_length=300)
    opening_hours: str = Field(default="", max_length=2000)
    services: str = Field(default="", max_length=4000)
    customer_languages: list[str] = Field(default_factory=list)

    @field_validator("customer_languages")
    @classmethod
    def _languages(cls, v: list[str]) -> list[str]:
        return validate_languages(v)


def _profile(b: Business) -> ProfileOut:
    return ProfileOut(
        id=str(b.id),
        name=b.name,
        description=b.description,
        address=b.address,
        opening_hours=b.opening_hours,
        services=b.services,
        timezone=b.timezone,
        customer_languages=list(b.customer_languages),
    )


@router.get("/profile", response_model=ProfileOut)
async def get_profile(business: CurrentBusiness) -> ProfileOut:
    return _profile(business)


@router.put("/profile", response_model=ProfileOut)
async def update_profile(body: ProfileUpdate, business: CurrentBusiness, session: SessionDep) -> ProfileOut:
    for field, value in body.model_dump().items():
        setattr(business, field, value)
    await session.commit()
    return _profile(business)


class PhoneNumberOut(BaseModel):
    id: str
    e164: str
    label: str


class PhoneNumberCreate(BaseModel):
    e164: str
    label: str = Field(default="", max_length=60)

    @field_validator("e164")
    @classmethod
    def _e164(cls, v: str) -> str:
        return validate_phone(v)


@router.get("/phone-numbers", response_model=list[PhoneNumberOut])
async def list_phone_numbers(business: CurrentBusiness, session: SessionDep) -> list[PhoneNumberOut]:
    numbers = await session.scalars(
        select(BusinessPhoneNumber)
        .where(BusinessPhoneNumber.business_id == business.id)
        .order_by(BusinessPhoneNumber.created_at)
    )
    return [PhoneNumberOut(id=str(n.id), e164=n.e164, label=n.label) for n in numbers]


@router.post("/phone-numbers", response_model=PhoneNumberOut, status_code=status.HTTP_201_CREATED)
async def add_phone_number(body: PhoneNumberCreate, business: CurrentBusiness, session: SessionDep) -> PhoneNumberOut:
    if await session.scalar(select(BusinessPhoneNumber.id).where(BusinessPhoneNumber.e164 == body.e164)):
        raise Conflict("This number is already registered")
    number = BusinessPhoneNumber(business_id=business.id, e164=body.e164, label=body.label.strip())
    session.add(number)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise Conflict("This number is already registered") from None
    return PhoneNumberOut(id=str(number.id), e164=number.e164, label=number.label)


@router.delete("/phone-numbers/{number_id}", status_code=204)
async def delete_phone_number(number_id: uuid.UUID, business: CurrentBusiness, session: SessionDep) -> Response:
    number = await session.scalar(
        select(BusinessPhoneNumber)
        .where(BusinessPhoneNumber.id == number_id, BusinessPhoneNumber.business_id == business.id)
        .with_for_update()
    )
    if number is None:
        raise NotFound("Phone number not found")
    count = await session.scalar(
        select(func.count()).select_from(BusinessPhoneNumber).where(BusinessPhoneNumber.business_id == business.id)
    )
    if count <= 1:
        raise Conflict("A business must keep at least one phone number")
    await session.delete(number)
    await session.commit()
    return Response(status_code=204)


class SlotCreate(BaseModel):
    date: date
    start_time: time
    end_time: time


@router.get("/slots", response_model=list[SlotView])
async def list_slots(
    business: CurrentBusiness, session: SessionDep, from_: Annotated[date | None, Query(alias="from")] = None
) -> list[SlotView]:
    return await booking_service.list_slots(session, business, from_)


@router.post("/slots", response_model=SlotView, status_code=status.HTTP_201_CREATED)
async def create_slot(body: SlotCreate, business: CurrentBusiness, session: SessionDep, redis: RedisDep) -> SlotView:
    slot = await booking_service.create_slot(session, business, body.date, body.start_time, body.end_time)
    await booking_service.notify_slot_change(redis, business.id, slot.id)
    return slot


@router.delete("/slots/{slot_id}", status_code=204)
async def delete_slot(slot_id: uuid.UUID, business: CurrentBusiness, session: SessionDep, redis: RedisDep) -> Response:
    await booking_service.delete_slot(session, business.id, slot_id)
    await booking_service.notify_slot_change(redis, business.id, slot_id)
    return Response(status_code=204)
