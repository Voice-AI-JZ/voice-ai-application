from __future__ import annotations

import os

from alembic import context
from sqlalchemy import create_engine, pool, text

from app.config import get_settings
from app.models import Base

config = context.config
target_metadata = Base.metadata

# Session-level advisory lock held for the whole run: two migration Jobs for the same database (a retried sync, two
# releases racing) run one after the other; the second then finds nothing to do. Arbitrary constant, project-wide.
MIGRATION_LOCK_ID = 7_220_431_001
# A DDL statement waiting for a table lock blocks every query queued behind it; give up instead (the Job fails, the
# deployment stops, nothing half-applied stays because each migration runs in one transaction). Override per run.
LOCK_TIMEOUT = os.environ.get("MIGRATION_LOCK_TIMEOUT", "10s")


def _url() -> str:
    # Allows tests to point Alembic at another database: `alembic -x db_url=... upgrade head`.
    return context.get_x_argument(as_dictionary=True).get("db_url") or get_settings().sync_database_url


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # Prepared statements off when going through a transaction-mode pooler (see app.db.create_sync_engine_for).
    connect_args = {"prepare_threshold": None} if get_settings().db_pooler_mode == "transaction" else {}
    engine = create_engine(_url(), poolclass=pool.NullPool, connect_args=connect_args)
    with engine.connect() as connection:
        # Both settings are session-level, so they survive the commits below and apply to every migration.
        connection.execute(text("SELECT pg_advisory_lock(:id)"), {"id": MIGRATION_LOCK_ID})
        connection.execute(text("SELECT set_config('lock_timeout', :value, false)"), {"value": LOCK_TIMEOUT})
        connection.commit()  # end the implicit transaction so Alembic controls its own
        try:
            context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
            with context.begin_transaction():
                context.run_migrations()
        finally:
            connection.rollback()  # no-op after a successful run; clears a failed transaction before unlocking
            connection.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": MIGRATION_LOCK_ID})
            connection.commit()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
