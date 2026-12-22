from __future__ import annotations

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
from app.scripts.seed import seed

TABLES = [User, Business, BusinessPhoneNumber, ReceptionistProfile, ReceptionistAssignment]


def _counts(session: Session) -> dict[str, int]:
    return {m.__tablename__: session.scalar(sa.select(sa.func.count()).select_from(m)) for m in TABLES}


def test_seed_contents_and_idempotency(seeded) -> None:
    engine = sa.create_engine(get_settings().sync_database_url)
    with Session(engine) as session:
        roles = dict(session.execute(sa.select(User.role, sa.func.count()).group_by(User.role)).all())
        assert roles[UserRole.admin] >= 1 and roles[UserRole.business] >= 1

        business = session.scalar(sa.select(Business).where(Business.name == "Müller Haustechnik GmbH"))
        assert business is not None
        numbers = session.scalars(
            sa.select(BusinessPhoneNumber.e164).where(BusinessPhoneNumber.business_id == business.id)
        ).all()
        assert len(numbers) == 2

        languages = dict(
            session.execute(
                sa.select(User.email, ReceptionistProfile.languages).join(
                    ReceptionistProfile, ReceptionistProfile.user_id == User.id
                )
            ).all()
        )
        assert languages["anna.schmidt@guptagu.demo"] == ["de", "en"]
        assert languages["ravi.kumar@guptagu.demo"] == ["en", "hi"]
        assert languages["lukas.weber@guptagu.demo"] == ["de"]
        assert languages["sofia.garcia@guptagu.demo"] == ["es", "en", "it"]

        assert languages["emily.clarke@guptagu.demo"] == ["en"]
        assert languages["james.okafor@guptagu.demo"] == ["en", "fr"]
        assert languages["priya.sharma@guptagu.demo"] == ["en", "hi"]
        assert languages["oliver.bennett@guptagu.demo"] == ["en"]

        def assigned_to(name: str) -> set[str]:
            return set(
                session.scalars(
                    sa.select(User.email)
                    .join(ReceptionistAssignment, ReceptionistAssignment.receptionist_id == User.id)
                    .join(Business, Business.id == ReceptionistAssignment.business_id)
                    .where(Business.name == name)
                )
            )

        assert {"anna.schmidt@guptagu.demo", "ravi.kumar@guptagu.demo", "lukas.weber@guptagu.demo"} <= assigned_to(
            "Müller Haustechnik GmbH"
        )
        assert assigned_to("Riverside Dental Practice") >= {
            "emily.clarke@guptagu.demo",
            "james.okafor@guptagu.demo",
            "priya.sharma@guptagu.demo",
        }
        assert assigned_to("Northgate Auto Care") >= {
            "emily.clarke@guptagu.demo",
            "priya.sharma@guptagu.demo",
            "oliver.bennett@guptagu.demo",
        }
        # The German-speaking demo receptionists stay with the German business; Sofia stays unassigned everywhere.
        uk = assigned_to("Riverside Dental Practice") | assigned_to("Northgate Auto Care")
        assert not {"anna.schmidt@guptagu.demo", "lukas.weber@guptagu.demo", "sofia.garcia@guptagu.demo"} & uk
        assert "sofia.garcia@guptagu.demo" not in assigned_to("Müller Haustechnik GmbH")

        for name, timezone, numbers_expected in (
            ("Riverside Dental Practice", "Europe/London", {"+442079460100", "+442079460101"}),
            ("Northgate Auto Care", "Europe/London", {"+441614960100", "+441614960101"}),
        ):
            uk_business = session.scalar(sa.select(Business).where(Business.name == name))
            assert uk_business is not None and uk_business.timezone == timezone
            assert "en" in uk_business.customer_languages
            assert (
                set(
                    session.scalars(
                        sa.select(BusinessPhoneNumber.e164).where(BusinessPhoneNumber.business_id == uk_business.id)
                    )
                )
                == numbers_expected
            )

        password_hashes = session.scalars(sa.select(User.password_hash)).all()
        assert all(h.startswith("$argon2id$") for h in password_hashes)

        before = _counts(session)

    with Session(engine) as session, session.begin():
        created = seed(session)
    assert sum(created.values()) == 0

    with Session(engine) as session:
        assert _counts(session) == before
    engine.dispose()


def test_demo_slots_for_every_business_in_its_own_timezone(seeded) -> None:
    from zoneinfo import ZoneInfo

    from app.models.scheduling import AppointmentSlot
    from app.scripts.seed import BUSINESSES, DEMO_SLOT_TIMES, seed_demo_slots

    engine = sa.create_engine(get_settings().sync_database_url)
    with Session(engine) as session:  # never committed: other tests create their own slots
        session.execute(sa.delete(AppointmentSlot))
        created = seed_demo_slots(session, days=2)
        assert created == len(BUSINESSES) * 2 * len(DEMO_SLOT_TIMES)
        for name in ("Müller Haustechnik GmbH", "Riverside Dental Practice", "Northgate Auto Care"):
            business = session.scalar(sa.select(Business).where(Business.name == name))
            starts = session.scalars(
                sa.select(AppointmentSlot.start_at).where(AppointmentSlot.business_id == business.id)
            ).all()
            local = sorted(s.astimezone(ZoneInfo(business.timezone)) for s in starts)
            assert len(local) == 2 * len(DEMO_SLOT_TIMES)
            assert {(t.hour, t.minute) for t in local} == set(DEMO_SLOT_TIMES)
            assert all(t.weekday() != 6 for t in local)
        assert seed_demo_slots(session, days=2) == 0  # every business now has future slots
        session.rollback()
    engine.dispose()
