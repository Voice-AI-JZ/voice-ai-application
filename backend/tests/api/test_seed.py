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
        assert languages["anna.schmidt@egroup.demo"] == ["de", "en"]
        assert languages["ravi.kumar@egroup.demo"] == ["en", "hi"]
        assert languages["lukas.weber@egroup.demo"] == ["de"]
        assert languages["sofia.garcia@egroup.demo"] == ["es", "en", "it"]

        assigned = set(
            session.scalars(
                sa.select(User.email)
                .join(ReceptionistAssignment, ReceptionistAssignment.receptionist_id == User.id)
                .where(ReceptionistAssignment.business_id == business.id)
            )
        )
        assert {"anna.schmidt@egroup.demo", "ravi.kumar@egroup.demo", "lukas.weber@egroup.demo"} <= assigned
        assert "sofia.garcia@egroup.demo" not in assigned

        password_hashes = session.scalars(sa.select(User.password_hash)).all()
        assert all(h.startswith("$argon2id$") for h in password_hashes)

        before = _counts(session)

    with Session(engine) as session, session.begin():
        created = seed(session)
    assert sum(created.values()) == 0

    with Session(engine) as session:
        assert _counts(session) == before
    engine.dispose()
