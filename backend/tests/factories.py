"""Direct-DB helpers for building test fixtures that the public API cannot create (e.g. extra businesses)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.identity import (
    Business,
    BusinessPhoneNumber,
    ReceptionistAssignment,
    ReceptionistProfile,
    User,
    UserRole,
)
from app.security import hash_password

DEFAULT_PASSWORD = "Factory123"


def sync_engine() -> sa.Engine:
    return sa.create_engine(get_settings().sync_database_url)


def berlin_day(offset_days: int) -> date:
    return (datetime.now(ZoneInfo("Europe/Berlin")) + timedelta(days=offset_days)).date()


def create_business(languages: list[str] | None = None) -> dict:
    """A second business with its own owner and phone number; returns ids and credentials."""
    suffix = uuid.uuid4().hex[:8]
    engine = sync_engine()
    with Session(engine) as session, session.begin():
        owner = User(
            email=f"owner.{suffix}@other.demo",
            password_hash=hash_password(DEFAULT_PASSWORD),
            full_name=f"Owner {suffix}",
            role=UserRole.business,
        )
        session.add(owner)
        session.flush()
        business = Business(
            owner_user_id=owner.id, name=f"Other Business {suffix}", customer_languages=languages or ["en"]
        )
        session.add(business)
        session.flush()
        e164 = f"+4969900{int(suffix, 16) % 10**6:06d}"
        session.add(BusinessPhoneNumber(business_id=business.id, e164=e164, label="Main"))
        result = {"business_id": str(business.id), "email": owner.email, "password": DEFAULT_PASSWORD, "e164": e164}
    engine.dispose()
    return result


def create_receptionist(languages: list[str], assign_to: list[str] | None = None) -> dict:
    suffix = uuid.uuid4().hex[:8]
    engine = sync_engine()
    with Session(engine) as session, session.begin():
        user = User(
            email=f"rec.{suffix}@guptagu.demo",
            password_hash=hash_password(DEFAULT_PASSWORD),
            full_name=f"Receptionist {suffix}",
            role=UserRole.receptionist,
        )
        user.receptionist_profile = ReceptionistProfile(languages=languages)
        session.add(user)
        session.flush()
        for business_id in assign_to or []:
            session.add(ReceptionistAssignment(receptionist_id=user.id, business_id=uuid.UUID(business_id)))
        result = {"id": str(user.id), "email": user.email, "password": DEFAULT_PASSWORD}
    engine.dispose()
    return result


def seeded_business_id() -> str:
    engine = sync_engine()
    with Session(engine) as session:
        business_id = session.scalar(sa.select(Business.id).where(Business.name == "Müller Haustechnik GmbH"))
    engine.dispose()
    return str(business_id)
