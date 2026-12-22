"""Idempotent demo data: one admin, three businesses (with phone numbers) and their receptionists.

    uv run python -m app.scripts.seed [--with-slots]

Existing rows are never modified; missing seed accounts are created. Assignments are only made when a receptionist is
first created, so an admin's later un-assignment is not undone by re-running the seed.

The businesses' knowledge documents are not created here: this runs in the migration Job, which has no access to the
documents bucket. The API uploads them (app/services/demo_documents.py, SEED_DEMO_DOCUMENTS).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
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

ADMIN = {"email": "admin@guptagu.demo", "password": "Admin@12345", "full_name": "Guptagu Admin"}

BUSINESS_PASSWORD = "Business@12345"
RECEPTIONIST_PASSWORD = "Reception@123"


@dataclass(frozen=True)
class SeedBusiness:
    key: str  # stable id: receptionist assignments and the folder of the bundled documents (app/demo_data/documents)
    owner_email: str
    owner_name: str
    profile: dict[str, Any]
    numbers: list[tuple[str, str]]
    owner_password: str = BUSINESS_PASSWORD


MUELLER = SeedBusiness(
    key="mueller-haustechnik",
    owner_email="owner@mueller-haustechnik.demo",
    owner_name="Thomas Müller",
    profile={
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
    },
    # Bundesnetzagentur range reserved for film/TV (030 23125 xxx): never a real subscriber.
    numbers=[("+493023125100", "Main line"), ("+493023125101", "Emergency line")],
)

RIVERSIDE_DENTAL = SeedBusiness(
    key="riverside-dental",
    owner_email="owner@riverside-dental.demo",
    owner_name="Sarah Whitmore",
    profile={
        "name": "Riverside Dental Practice",
        "description": (
            "Independent family dental practice in Southwark, London, since 2009. Private and NHS dentistry: "
            "check-ups, hygiene, fillings, cosmetic treatments and same-day emergency appointments."
        ),
        "address": "12 Riverside Walk, London SE1 9AB",
        "opening_hours": "Monday–Friday 08:30–18:00, Saturday 09:00–13:00, closed on Sundays and bank holidays. "
        "Same-day emergency appointments on weekdays for patients in pain.",
        "services": "Dental check-ups; hygienist cleaning; fillings; root canal treatment; crowns and bridges; "
        "teeth whitening; clear aligners; children's dentistry; emergency dental care.",
        "timezone": "Europe/London",
        "customer_languages": ["en", "hi", "fr"],
    },
    # Ofcom range reserved for drama (020 7946 0xxx): never a real subscriber.
    numbers=[("+442079460100", "Reception"), ("+442079460101", "Emergency line")],
)

NORTHGATE_AUTO = SeedBusiness(
    key="northgate-auto",
    owner_email="owner@northgate-autocare.demo",
    owner_name="Daniel Hughes",
    profile={
        "name": "Northgate Auto Care",
        "description": (
            "Independent garage in Manchester since 2004. MOT testing, servicing and repairs for all makes, "
            "including hybrid and electric cars, plus local breakdown recovery."
        ),
        "address": "Unit 7, Northgate Trading Estate, Manchester M4 6AB",
        "opening_hours": "Monday–Friday 07:30–18:00, Saturday 08:00–14:00, closed on Sundays and bank holidays. "
        "Breakdown recovery within 15 miles every day from 07:00 to 22:00.",
        "services": "MOT testing; interim, full and major servicing; diagnostics; brakes; clutch and gearbox repair; "
        "tyres and wheel alignment; air-conditioning re-gas; hybrid and EV servicing; breakdown recovery.",
        "timezone": "Europe/London",
        "customer_languages": ["en", "hi"],
    },
    # Ofcom range reserved for drama (0161 496 0xxx): never a real subscriber.
    numbers=[("+441614960100", "Workshop"), ("+441614960101", "Breakdown recovery")],
)

BUSINESSES = [MUELLER, RIVERSIDE_DENTAL, NORTHGATE_AUTO]

# The first business, kept under the names the tests and the frontend's demo login use.
BUSINESS_OWNER = {"email": MUELLER.owner_email, "password": MUELLER.owner_password, "full_name": MUELLER.owner_name}
BUSINESS = MUELLER.profile
BUSINESS_NUMBERS = MUELLER.numbers


@dataclass
class SeedReceptionist:
    email: str
    full_name: str
    languages: list[str]
    businesses: tuple[str, ...]  # SeedBusiness.key values; empty = unassigned
    password: str = field(default=RECEPTIONIST_PASSWORD)


RECEPTIONISTS = [
    SeedReceptionist("anna.schmidt@guptagu.demo", "Anna Schmidt", ["de", "en"], (MUELLER.key,)),
    SeedReceptionist("ravi.kumar@guptagu.demo", "Ravi Kumar", ["en", "hi"], (MUELLER.key,)),
    SeedReceptionist("lukas.weber@guptagu.demo", "Lukas Weber", ["de"], (MUELLER.key,)),
    SeedReceptionist("sofia.garcia@guptagu.demo", "Sofia García", ["es", "en", "it"], ()),  # shows the empty state
    SeedReceptionist("emily.clarke@guptagu.demo", "Emily Clarke", ["en"], (RIVERSIDE_DENTAL.key, NORTHGATE_AUTO.key)),
    SeedReceptionist("james.okafor@guptagu.demo", "James Okafor", ["en", "fr"], (RIVERSIDE_DENTAL.key,)),
    SeedReceptionist(
        "priya.sharma@guptagu.demo", "Priya Sharma", ["en", "hi"], (RIVERSIDE_DENTAL.key, NORTHGATE_AUTO.key)
    ),
    SeedReceptionist("oliver.bennett@guptagu.demo", "Oliver Bennett", ["en"], (NORTHGATE_AUTO.key,)),
]


def seeding_refused(settings: Settings) -> str | None:
    """Demo accounts have published passwords: never create demo data in production."""
    if (settings.deployment_environment or "").lower() in ("production", "prod"):
        return "Demo data is refused when DEPLOYMENT_ENVIRONMENT is production"
    return None


def _get_or_create_user(session: Session, email: str, password: str, full_name: str, role: UserRole):
    user = session.scalar(sa.select(User).where(User.email == email))
    if user is not None:
        return user, False
    user = User(email=email, password_hash=hash_password(password), full_name=full_name, role=role)
    session.add(user)
    session.flush()
    return user, True


def _ensure_business(session: Session, spec: SeedBusiness, created: dict[str, int]) -> Business:
    owner, new = _get_or_create_user(session, spec.owner_email, spec.owner_password, spec.owner_name, UserRole.business)
    created["users"] += new
    business = session.scalar(sa.select(Business).where(Business.owner_user_id == owner.id))
    if business is None:
        business = Business(owner_user_id=owner.id, **spec.profile)
        session.add(business)
        session.flush()
        created["businesses"] += 1
    for e164, label in spec.numbers:
        exists = session.scalar(sa.select(BusinessPhoneNumber.id).where(BusinessPhoneNumber.e164 == e164))
        if exists is None:
            session.add(BusinessPhoneNumber(business_id=business.id, e164=e164, label=label))
            created["phone_numbers"] += 1
    return business


def seed(session: Session) -> dict[str, int]:
    created = {"users": 0, "businesses": 0, "phone_numbers": 0, "assignments": 0}

    admin, new = _get_or_create_user(session, ADMIN["email"], ADMIN["password"], ADMIN["full_name"], UserRole.admin)
    created["users"] += new

    businesses = {spec.key: _ensure_business(session, spec, created) for spec in BUSINESSES}

    for r in RECEPTIONISTS:
        user, new = _get_or_create_user(session, r.email, r.password, r.full_name, UserRole.receptionist)
        if new:
            created["users"] += 1
            session.add(ReceptionistProfile(user_id=user.id, languages=r.languages))
            for key in r.businesses:
                session.add(
                    ReceptionistAssignment(
                        receptionist_id=user.id, business_id=businesses[key].id, assigned_by=admin.id
                    )
                )
                created["assignments"] += 1

    session.flush()
    return created


DEMO_SLOT_TIMES = [(9, 0), (10, 0), (11, 0), (14, 0), (15, 0), (16, 0)]


def seed_demo_slots(session: Session, days: int = 7) -> int:
    """30-minute slots on the next `days` working days of each demo business, in its own timezone; a business that
    already has future slots gets none."""
    from datetime import UTC, datetime, time, timedelta
    from zoneinfo import ZoneInfo

    from app.models.scheduling import AppointmentSlot

    now = datetime.now(UTC)
    created = 0
    for spec in BUSINESSES:
        business = session.scalar(
            sa.select(Business).join(User, User.id == Business.owner_user_id).where(User.email == spec.owner_email)
        )
        if business is None:
            continue
        has_future = session.scalar(
            sa.select(AppointmentSlot.id)
            .where(AppointmentSlot.business_id == business.id, AppointmentSlot.start_at > now)
            .limit(1)
        )
        if has_future:
            continue
        tz = ZoneInfo(business.timezone)
        day = datetime.now(tz).date()
        added = 0
        while added < days * len(DEMO_SLOT_TIMES):
            day += timedelta(days=1)
            if day.weekday() == 6:  # every demo business is closed on Sundays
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
                added += 1
        created += added
    session.flush()
    return created


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Seed demo data")
    parser.add_argument("--with-slots", action="store_true", help="also create demo appointment slots")
    args = parser.parse_args()
    # No production refusal here: the release Job refuses SEED_DEMO_DATA in production, and running this module by
    # hand there is the documented demo-only exception (docs/aws/setup-guide.md, "Logging in to production").
    engine = create_sync_engine_for(get_settings())
    with Session(engine) as session, session.begin():
        created = seed(session)
        if args.with_slots:
            created["slots"] = seed_demo_slots(session)
    engine.dispose()
    print("Seed complete:", ", ".join(f"{k} +{v}" for k, v in created.items()))


if __name__ == "__main__":
    main()
