"""Release step, run once per deployment before the new pods start (Argo CD PreSync hook Job on Kubernetes).

    python -m app.scripts.release                        # alembic upgrade head
    SEED_DEMO_DATA=true python -m app.scripts.release    # + demo accounts and slots (idempotent; refused in production)

With SMOKE_ACCOUNT_EMAIL and SMOKE_ACCOUNT_PASSWORD set it also makes sure the synthetic monitoring account exists
(a business owner whose business has no phone numbers, so it never appears in the call simulator); the PostSync smoke
test (`app.scripts.smoke`) signs in with it. Real customer accounts are never used for verification.

Migrations take a Postgres advisory lock (alembic/env.py), so concurrent runs against one database are serialised.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import create_sync_engine_for
from app.models.identity import Business, User, UserRole
from app.security import hash_password, verify_password
from app.validation import validate_password_strength

BACKEND_DIR = Path(__file__).resolve().parents[2]
SMOKE_BUSINESS_NAME = "Synthetic monitoring (not a customer)"
logger = logging.getLogger("voiceai.release")


def _flag(name: str) -> bool:
    return os.environ.get(name, "").lower() in ("1", "true", "yes")


def seeding_refused(settings: Settings) -> str | None:
    """Demo accounts have published passwords: never create them in production."""
    if (settings.deployment_environment or "").lower() in ("production", "prod"):
        return "SEED_DEMO_DATA is refused when DEPLOYMENT_ENVIRONMENT is production"
    return None


def ensure_smoke_account(session: Session, email: str, password: str) -> str:
    """Create or repair the synthetic monitoring owner and its business. Returns created | updated | unchanged."""
    validate_password_strength(password)
    email = email.strip().lower()
    user = session.scalar(sa.select(User).where(User.email == email))
    result = "unchanged"
    if user is None:
        user = User(
            email=email, password_hash=hash_password(password), full_name="Synthetic Monitor", role=UserRole.business
        )
        session.add(user)
        session.flush()
        result = "created"
    elif user.role != UserRole.business:
        raise ValueError(f"{email} exists with role {user.role.value}; the smoke account must be a business owner")
    elif not verify_password(user.password_hash, password):  # rotated in Secrets Manager
        user.password_hash = hash_password(password)
        user.password_changed_at = sa.func.now()
        result = "updated"
    if session.scalar(sa.select(Business.id).where(Business.owner_user_id == user.id)) is None:
        session.add(
            Business(
                owner_user_id=user.id,
                name=SMOKE_BUSINESS_NAME,
                description="Used by automated deployment checks. Has no phone numbers and takes no calls.",
                customer_languages=["en"],
            )
        )
        result = "created" if result == "created" else "updated"
    session.flush()
    return result


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    logger.info("Running database migrations (release %s)", settings.app_release or "unknown")
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND_DIR, check=True)
    logger.info("Migrations complete")

    if _flag("SEED_DEMO_DATA"):
        refused = seeding_refused(settings)
        if refused:
            logger.error(refused)
            return 2
        subprocess.run([sys.executable, "-m", "app.scripts.seed", "--with-slots"], cwd=BACKEND_DIR, check=True)

    email, password = os.environ.get("SMOKE_ACCOUNT_EMAIL"), os.environ.get("SMOKE_ACCOUNT_PASSWORD")
    if email and password:
        engine = create_sync_engine_for(settings, pool_size=1, max_overflow=0)
        try:
            with Session(engine) as session, session.begin():
                logger.info("Synthetic monitoring account: %s", ensure_smoke_account(session, email, password))
        finally:
            engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
