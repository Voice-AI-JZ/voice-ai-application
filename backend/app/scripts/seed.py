"""Idempotent demo data: one admin, one business (with phone numbers) and four receptionists.

    uv run python -m app.scripts.seed

Existing rows are never modified; missing seed accounts are created. Assignments are only made when a receptionist is
first created, so an admin's later un-assignment is not undone by re-running the seed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import create_sync_engine_for
from app.models.identity import (
    Business,
    BusinessPhoneNumber,
    ReceptionistAssignment,
    ReceptionistProfile,
    User,
    UserRole,
)
from app.security import hash_password

ADMIN = {"email": "admin@egroup.demo", "password": "Admin@12345", "full_name": "eGroup Admin"}

BUSINESS_OWNER = {
    "email": "owner@mueller-haustechnik.demo",
    "password": "Business@12345",
    "full_name": "Thomas Müller",
}

BUSINESS = {
    "name": "Müller Haustechnik GmbH",
    "description": (
        "Family-run plumbing, heating and sanitary company in Berlin since 1998. "
        "We install and repair heating systems, boilers, bathrooms and water pipes for homes and offices."
    ),
    "address": "Schönhauser Allee 120, 10437 Berlin",
    "opening_hours": "Monday–Friday 08:00–18:00, Saturday 09:00–13:00, closed on Sundays and public holidays. "
    "24/7 emergency service for burst pipes, gas smells and heating failures.",
    "services": "Heating installation and maintenance; boiler repair; bathroom renovation; leak detection; "
    "pipe repair; drain cleaning; water heater installation; annual heating inspection.",
    "timezone": "Europe/Berlin",
    "customer_languages": ["de", "en", "hi", "es"],
}

# Bundesnetzagentur ranges reserved for film/TV (030 23125 xxx) — never real subscribers.
BUSINESS_NUMBERS = [("+493023125100", "Main line"), ("+493023125101", "Emergency line")]

RECEPTIONIST_PASSWORD = "Reception@123"


@dataclass
class SeedReceptionist:
    email: str
    full_name: str
    languages: list[str]
    assign: bool
    password: str = field(default=RECEPTIONIST_PASSWORD)


RECEPTIONISTS = [
    SeedReceptionist("anna.schmidt@egroup.demo", "Anna Schmidt", ["de", "en"], assign=True),
    SeedReceptionist("ravi.kumar@egroup.demo", "Ravi Kumar", ["en", "hi"], assign=True),
    SeedReceptionist("lukas.weber@egroup.demo", "Lukas Weber", ["de"], assign=True),
    SeedReceptionist("sofia.garcia@egroup.demo", "Sofia García", ["es", "en", "it"], assign=False),
]


def _get_or_create_user(session: Session, email: str, password: str, full_name: str, role: UserRole):
    user = session.scalar(sa.select(User).where(User.email == email))
    if user is not None:
        return user, False
    user = User(email=email, password_hash=hash_password(password), full_name=full_name, role=role)
    session.add(user)
    session.flush()
    return user, True


def seed(session: Session) -> dict[str, int]:
    created = {"users": 0, "businesses": 0, "phone_numbers": 0, "assignments": 0}

    admin, new = _get_or_create_user(session, ADMIN["email"], ADMIN["password"], ADMIN["full_name"], UserRole.admin)
    created["users"] += new

    owner, new = _get_or_create_user(
        session, BUSINESS_OWNER["email"], BUSINESS_OWNER["password"], BUSINESS_OWNER["full_name"], UserRole.business
    )
    created["users"] += new

    business = session.scalar(sa.select(Business).where(Business.owner_user_id == owner.id))
    if business is None:
        business = Business(owner_user_id=owner.id, **BUSINESS)
        session.add(business)
        session.flush()
        created["businesses"] += 1

    for e164, label in BUSINESS_NUMBERS:
        exists = session.scalar(sa.select(BusinessPhoneNumber.id).where(BusinessPhoneNumber.e164 == e164))
        if exists is None:
            session.add(BusinessPhoneNumber(business_id=business.id, e164=e164, label=label))
            created["phone_numbers"] += 1

    for r in RECEPTIONISTS:
        user, new = _get_or_create_user(session, r.email, r.password, r.full_name, UserRole.receptionist)
        if new:
            created["users"] += 1
            session.add(ReceptionistProfile(user_id=user.id, languages=r.languages))
            if r.assign:
                session.add(
                    ReceptionistAssignment(receptionist_id=user.id, business_id=business.id, assigned_by=admin.id)
                )
                created["assignments"] += 1

    session.flush()
    return created


DEMO_SLOT_TIMES = [(9, 0), (10, 0), (11, 0), (14, 0), (15, 0), (16, 0)]


def seed_demo_slots(session: Session, days: int = 7) -> int:
    """30-minute slots on the next `days` working days, only if the business has no future slots yet."""
    from datetime import UTC, datetime, time, timedelta
    from zoneinfo import ZoneInfo

    from app.models.scheduling import AppointmentSlot

    owner = session.scalar(sa.select(User).where(User.email == BUSINESS_OWNER["email"]))
    business = session.scalar(sa.select(Business).where(Business.owner_user_id == owner.id)) if owner else None
    if business is None:
        return 0
    now = datetime.now(UTC)
    has_future = session.scalar(
        sa.select(AppointmentSlot.id)
        .where(AppointmentSlot.business_id == business.id, AppointmentSlot.start_at > now)
        .limit(1)
    )
    if has_future:
        return 0
    tz = ZoneInfo(business.timezone)
    day = datetime.now(tz).date()
    created = 0
    while created < days * len(DEMO_SLOT_TIMES):
        day += timedelta(days=1)
        if day.weekday() == 6:  # closed on Sundays
            continue
        for hour, minute in DEMO_SLOT_TIMES:
            start = datetime.combine(day, time(hour, minute), tzinfo=tz)
            session.add(
                AppointmentSlot(
                    business_id=business.id,
                    start_at=start.astimezone(UTC),
                    end_at=(start + timedelta(minutes=30)).astimezone(UTC),
                )
            )
            created += 1
    session.flush()
    return created


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Seed demo data")
    parser.add_argument("--with-slots", action="store_true", help="also create demo appointment slots")
    args = parser.parse_args()
    engine = create_sync_engine_for(get_settings())
    with Session(engine) as session, session.begin():
        created = seed(session)
        if args.with_slots:
            created["slots"] = seed_demo_slots(session)
    engine.dispose()
    print("Seed complete:", ", ".join(f"{k} +{v}" for k, v in created.items()))


if __name__ == "__main__":
    main()
