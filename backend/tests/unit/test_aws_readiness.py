"""Application behaviour the EKS deployment relies on (AWS migration AC-5)."""

from __future__ import annotations

import ssl

import pytest
import redis
import sqlalchemy as sa
from redis import asyncio as aioredis
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models.identity import Business, User, UserRole
from app.redis_client import make_async_redis, make_sync_redis
from app.scripts import release
from app.security import verify_password


def test_celery_requires_verified_tls_for_rediss_brokers() -> None:
    from app.workers.celery_app import broker_ssl_options

    assert broker_ssl_options("rediss://:token@master.voiceai-dev.cache.amazonaws.com:6379/1") == {
        "ssl_cert_reqs": ssl.CERT_REQUIRED
    }
    assert broker_ssl_options("redis://127.0.0.1:46379/0") is None


def test_redis_clients_use_tls_with_certificate_checks_for_rediss_urls() -> None:
    url = "rediss://:token@master.voiceai-dev.cache.amazonaws.com:6379/0"
    for client in (make_sync_redis(url), make_async_redis(url)):
        pool = client.connection_pool
        assert pool.connection_class in (redis.SSLConnection, aioredis.SSLConnection)
        assert pool.connection_kwargs.get("ssl_cert_reqs", "required") in ("required", ssl.CERT_REQUIRED)
        assert pool.connection_kwargs["password"] == "token"


def test_voice_worker_drains_for_the_configured_time(monkeypatch) -> None:
    from app.workers.voice_agent import agent

    settings = Settings(
        _env_file=None,
        voice_drain_timeout_s=900,
        livekit_url="wss://x.livekit.cloud",
        livekit_api_key="k",
        livekit_api_secret="s",
    )
    monkeypatch.setattr(agent, "setup_telemetry", lambda s: None)
    server = agent.build_server(settings)
    assert server._drain_timeout == 900


def test_demo_seeding_is_refused_in_production() -> None:
    assert release.seeding_refused(Settings(_env_file=None, deployment_environment="production"))
    assert release.seeding_refused(Settings(_env_file=None, deployment_environment="staging")) is None


def test_release_refuses_to_seed_production_after_migrating(monkeypatch) -> None:
    ran = []
    monkeypatch.setattr(release.subprocess, "run", lambda cmd, **kw: ran.append(cmd[2:]))
    monkeypatch.setattr(release, "get_settings", lambda: Settings(_env_file=None, deployment_environment="production"))
    monkeypatch.setenv("SEED_DEMO_DATA", "true")
    monkeypatch.delenv("SMOKE_ACCOUNT_EMAIL", raising=False)
    assert release.main() == 2
    assert ran == [["alembic", "upgrade", "head"]]  # migrated, never seeded


@pytest.fixture
def db_session(migrated_database):
    engine = sa.create_engine(get_settings().sync_database_url)
    with Session(engine) as session:
        yield session
        session.rollback()
    engine.dispose()


def test_smoke_account_is_created_once_and_follows_password_rotation(db_session: Session) -> None:
    email = "Synthetic.Monitor@Example.com"
    assert release.ensure_smoke_account(db_session, email, "First-pass-123") == "created"
    assert release.ensure_smoke_account(db_session, email, "First-pass-123") == "unchanged"
    assert release.ensure_smoke_account(db_session, email, "Second-pass-456") == "updated"
    user = db_session.scalar(sa.select(User).where(User.email == email.lower()))
    assert user.role == UserRole.business and verify_password(user.password_hash, "Second-pass-456")
    business = db_session.scalar(sa.select(Business).where(Business.owner_user_id == user.id))
    assert business.name == release.SMOKE_BUSINESS_NAME and business.phone_numbers == []  # never a callable line


def test_smoke_account_never_takes_over_another_role(db_session: Session) -> None:
    db_session.add(User(email="admin-smoke@example.com", password_hash="x", full_name="A", role=UserRole.admin))
    db_session.flush()
    with pytest.raises(ValueError, match="business owner"):
        release.ensure_smoke_account(db_session, "admin-smoke@example.com", "Some-pass-123")


def test_dispatcher_heartbeat_file_is_optional_and_touched(monkeypatch, tmp_path) -> None:
    from app.workers import dispatcher

    monkeypatch.delenv("DISPATCHER_HEARTBEAT_FILE", raising=False)
    assert dispatcher.heartbeat_file() is None
    dispatcher.touch(None)  # no-op without the variable

    target = tmp_path / "alive"
    monkeypatch.setenv("DISPATCHER_HEARTBEAT_FILE", str(target))
    dispatcher.touch(dispatcher.heartbeat_file())
    assert target.exists()
    dispatcher.touch(tmp_path / "missing-dir" / "alive")  # an unwritable path only logs a warning
