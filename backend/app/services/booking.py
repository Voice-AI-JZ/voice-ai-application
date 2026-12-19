"""Appointment slots and bookings — the single implementation used by the business owner, receptionists and the AI.

Times are entered and displayed in the business's timezone and stored as timestamptz.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from opentelemetry import trace
from pydantic import BaseModel
from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import EXCLUSION_VIOLATION, UNIQUE_VIOLATION, Conflict, Invalid, NotFound, sqlstate
from app.models.identity import Business, User
from app.models.scheduling import AppointmentSlot, BookedBy, Booking, BookingStatus
from app.realtime.channels import publish_business_event
from app.telemetry import metrics as tm

tracer = trace.get_tracer("voiceai.booking")

MIN_SLOT_MINUTES = 5
MAX_SLOT_MINUTES = 480


class BookingView(BaseModel):
    id: str
    customer_name: str
    customer_email: str
    customer_phone: str
    notes: str
    preferred_language: str | None
    booked_by: BookedBy
    booked_by_name: str | None
    call_id: str | None
    created_at: datetime


class SlotView(BaseModel):
    id: str
    date: date
    start_time: str
    end_time: str
    start_at: datetime
    end_at: datetime
    status: str  # "available" | "booked"
    booking: BookingView | None


class CustomerDetails(BaseModel):
    customer_name: str
    customer_email: str
    customer_phone: str
    notes: str = ""
    preferred_language: str | None = None


async def notify_slot_change(redis, business_id: uuid.UUID, slot_id) -> None:
    """Tell connected owners/receptionists of this business to refresh (delivered by the realtime gateway)."""
    await publish_business_event(
        redis, str(business_id), {"type": "slot.updated", "business_id": str(business_id), "slot_id": str(slot_id)}
    )


def utcnow() -> datetime:
    return datetime.now(UTC)


def local_today(business: Business, now: datetime | None = None) -> date:
    return (now or utcnow()).astimezone(ZoneInfo(business.timezone)).date()


def local_to_utc(business: Business, day: date, at: time) -> datetime:
    """Interpret a wall-clock time in the business timezone (DST-aware) and convert to UTC."""
    return datetime.combine(day, at, tzinfo=ZoneInfo(business.timezone)).astimezone(UTC)


def _view(slot: AppointmentSlot, business: Business, booking: Booking | None, booker: str | None) -> SlotView:
    tz = ZoneInfo(business.timezone)
    start, end = slot.start_at.astimezone(tz), slot.end_at.astimezone(tz)
    booking_view = None
    if booking is not None:
        booking_view = BookingView(
            id=str(booking.id),
            customer_name=booking.customer_name,
            customer_email=booking.customer_email,
            customer_phone=booking.customer_phone,
            notes=booking.notes,
            preferred_language=booking.preferred_language,
            booked_by=booking.booked_by_type,
            booked_by_name=booker if booking.booked_by_type == BookedBy.receptionist else "AI assistant",
            call_id=str(booking.call_id) if booking.call_id else None,
            created_at=booking.created_at,
        )
    return SlotView(
        id=str(slot.id),
        date=start.date(),
        start_time=start.strftime("%H:%M"),
        end_time=end.strftime("%H:%M"),
        start_at=slot.start_at,
        end_at=slot.end_at,
        status="booked" if booking is not None else "available",
        booking=booking_view,
    )


async def _slots_with_bookings(session: AsyncSession, business: Business, *conditions) -> list[SlotView]:
    rows = await session.execute(
        select(AppointmentSlot, Booking, User.full_name)
        .outerjoin(Booking, and_(Booking.slot_id == AppointmentSlot.id, Booking.status == BookingStatus.booked))
        .outerjoin(User, User.id == Booking.booked_by_user_id)
        .where(AppointmentSlot.business_id == business.id, *conditions)
        .order_by(AppointmentSlot.start_at)
    )
    return [_view(slot, business, booking, booker) for slot, booking, booker in rows]


async def list_slots(session: AsyncSession, business: Business, from_date: date | None = None) -> list[SlotView]:
    start = local_to_utc(business, from_date or local_today(business), time.min)
    return await _slots_with_bookings(session, business, AppointmentSlot.end_at > start)


async def available_slots_on(session: AsyncSession, business: Business, day: date) -> list[SlotView]:
    start = local_to_utc(business, day, time.min)
    end = local_to_utc(business, day + timedelta(days=1), time.min)
    slots = await _slots_with_bookings(
        session,
        business,
        AppointmentSlot.start_at >= start,
        AppointmentSlot.start_at < end,
        AppointmentSlot.start_at > utcnow(),
    )
    return [s for s in slots if s.status == "available"]


async def next_available_slots(session: AsyncSession, business: Business) -> tuple[date | None, list[SlotView]]:
    """The earliest local date that still has a free future slot, with all free slots on that date."""
    first = await session.scalar(
        select(func.min(AppointmentSlot.start_at))
        .outerjoin(Booking, and_(Booking.slot_id == AppointmentSlot.id, Booking.status == BookingStatus.booked))
        .where(
            AppointmentSlot.business_id == business.id,
            AppointmentSlot.start_at > utcnow(),
            Booking.id.is_(None),
        )
    )
    if first is None:
        return None, []
    day = first.astimezone(ZoneInfo(business.timezone)).date()
    return day, await available_slots_on(session, business, day)


async def create_slot(
    session: AsyncSession, business: Business, day: date, start: time, end: time, now: datetime | None = None
) -> SlotView:
    start_at, end_at = local_to_utc(business, day, start), local_to_utc(business, day, end)
    if end_at <= start_at:
        raise Invalid("End time must be after start time")
    minutes = (end_at - start_at).total_seconds() / 60
    if not MIN_SLOT_MINUTES <= minutes <= MAX_SLOT_MINUTES:
        raise Invalid(f"Slots must be between {MIN_SLOT_MINUTES} minutes and {MAX_SLOT_MINUTES // 60} hours long")
    if start_at <= (now or utcnow()):
        raise Invalid("Slots must start in the future")
    slot = AppointmentSlot(business_id=business.id, start_at=start_at, end_at=end_at)
    session.add(slot)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        if sqlstate(exc) == EXCLUSION_VIOLATION:
            raise Conflict("This slot overlaps an existing slot") from None
        raise
    return _view(slot, business, None, None)


async def _get_slot(session: AsyncSession, business_id: uuid.UUID, slot_id: uuid.UUID, lock: bool = False):
    query = select(AppointmentSlot).where(AppointmentSlot.id == slot_id, AppointmentSlot.business_id == business_id)
    if lock:
        query = query.with_for_update()
    slot = await session.scalar(query)
    if slot is None:
        raise NotFound("Slot not found")
    return slot


async def _active_booking(session: AsyncSession, slot_id: uuid.UUID) -> Booking | None:
    return await session.scalar(
        select(Booking).where(Booking.slot_id == slot_id, Booking.status == BookingStatus.booked)
    )


async def delete_slot(session: AsyncSession, business_id: uuid.UUID, slot_id: uuid.UUID) -> None:
    slot = await _get_slot(session, business_id, slot_id, lock=True)
    if await _active_booking(session, slot.id) is not None:
        raise Conflict("This slot has a booking. Unbook the appointment first.")
    await session.delete(slot)
    await session.commit()


async def book_slot(
    session: AsyncSession,
    business: Business,
    slot_id: uuid.UUID,
    customer: CustomerDetails,
    *,
    booked_by_type: BookedBy,
    booked_by_user_id: uuid.UUID | None = None,
    call_id: uuid.UUID | None = None,
) -> SlotView:
    """Span and outcome counter around the booking; customer details never become attributes."""
    attributes = {
        "business_id": str(business.id),
        "slot_id": str(slot_id),
        "booking.by": booked_by_type.value,
        **({"call_id": str(call_id)} if call_id else {}),
    }
    with _recorded("book", booked_by_type.value, attributes):
        return await _book_slot(
            session,
            business,
            slot_id,
            customer,
            booked_by_type=booked_by_type,
            booked_by_user_id=booked_by_user_id,
            call_id=call_id,
        )


@contextmanager
def _recorded(action: str, by: str, attributes: dict[str, str]):
    """Span `booking.<action>` and `bookings{outcome}`: ok | conflict (taken, past) | not_found | error. A slot that
    somebody else was faster to book is a business outcome; only unexpected exceptions mark the span as failed."""
    with tracer.start_as_current_span(
        f"booking.{action}", attributes=attributes, record_exception=False, set_status_on_exception=False
    ) as span:
        outcome = "ok"
        try:
            yield
        except Conflict:
            outcome = "conflict"
            raise
        except NotFound:
            outcome = "not_found"
            raise
        except Exception as exc:
            outcome = "error"
            span.record_exception(exc)
            span.set_status(trace.StatusCode.ERROR, f"booking {action} failed")
            raise
        finally:
            span.set_attribute("booking.outcome", outcome)
            tm.bookings.add(1, {"action": action, "by": by, "outcome": outcome})


async def _book_slot(
    session: AsyncSession,
    business: Business,
    slot_id: uuid.UUID,
    customer: CustomerDetails,
    *,
    booked_by_type: BookedBy,
    booked_by_user_id: uuid.UUID | None,
    call_id: uuid.UUID | None,
) -> SlotView:
    # Row lock serialises concurrent attempts; the partial unique index is the final guard.
    slot = await _get_slot(session, business.id, slot_id, lock=True)
    if slot.start_at <= utcnow():
        raise Conflict("This slot is in the past")
    if await _active_booking(session, slot.id) is not None:
        await session.rollback()
        raise Conflict("Slot already booked")
    booking = Booking(
        slot_id=slot.id,
        business_id=business.id,
        customer_name=customer.customer_name,
        customer_email=customer.customer_email,
        customer_phone=customer.customer_phone,
        notes=customer.notes,
        preferred_language=customer.preferred_language,
        booked_by_type=booked_by_type,
        booked_by_user_id=booked_by_user_id,
        call_id=call_id,
    )
    session.add(booking)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        if sqlstate(exc) == UNIQUE_VIOLATION:
            raise Conflict("Slot already booked") from None
        raise
    await session.refresh(booking)
    booker = None
    if booked_by_user_id:
        booker = await session.scalar(select(User.full_name).where(User.id == booked_by_user_id))
    return _view(slot, business, booking, booker)


async def cancel_booking(
    session: AsyncSession, business_id: uuid.UUID, slot_id: uuid.UUID, cancelled_by: uuid.UUID | None
) -> None:
    with _recorded("cancel", BookedBy.receptionist.value, {"business_id": str(business_id), "slot_id": str(slot_id)}):
        slot = await _get_slot(session, business_id, slot_id, lock=True)
        booking = await _active_booking(session, slot.id)
        if booking is None:
            raise NotFound("This slot has no booking")
        booking.status = BookingStatus.cancelled
        booking.cancelled_at = utcnow()
        booking.cancelled_by_user_id = cancelled_by
        await session.commit()
