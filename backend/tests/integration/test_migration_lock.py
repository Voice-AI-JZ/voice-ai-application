"""Migrations hold a Postgres advisory lock (alembic/env.py): two migration Jobs never run DDL at the same time."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import sqlalchemy as sa

from app.config import get_settings

BACKEND_DIR = Path(__file__).resolve().parents[2]
LOCK_ID = 7_220_431_001  # alembic/env.py MIGRATION_LOCK_ID


def _alembic(*args: str) -> subprocess.Popen:
    env = {**os.environ, "DATABASE_URL": get_settings().database_url}
    return subprocess.Popen(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def test_a_second_migration_run_waits_for_the_first(migrated_database) -> None:
    engine = sa.create_engine(get_settings().sync_database_url)
    with engine.connect() as holder:
        holder.execute(sa.text("SELECT pg_advisory_lock(:id)"), {"id": LOCK_ID})
        holder.commit()
        waiting = _alembic("upgrade", "head")
        time.sleep(4)
        assert waiting.poll() is None, waiting.communicate()[0]  # blocked on the lock, not finished
        holder.execute(sa.text("SELECT pg_advisory_unlock(:id)"), {"id": LOCK_ID})
        holder.commit()
        output, _ = waiting.communicate(timeout=60)
    assert waiting.returncode == 0, output
    with engine.connect() as conn:  # the lock was released again
        assert conn.execute(sa.text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'")).scalar_one() == 0
    engine.dispose()


def test_a_migration_gives_up_instead_of_queueing_behind_a_table_lock(migrated_database) -> None:
    """Without lock_timeout a migration waiting for a busy table would block every query queued behind it."""
    engine = sa.create_engine(get_settings().sync_database_url)
    with engine.connect() as holder:
        holder.execute(sa.text("LOCK TABLE alembic_version IN ACCESS EXCLUSIVE MODE"))  # held until rollback
        env = {**os.environ, "DATABASE_URL": get_settings().database_url, "MIGRATION_LOCK_TIMEOUT": "1s"}
        started = time.monotonic()
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=BACKEND_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        elapsed = time.monotonic() - started
        holder.rollback()
    engine.dispose()
    assert result.returncode != 0 and "lock timeout" in (result.stdout + result.stderr)
    assert elapsed < 30
