"""Deployment guards (AC-14.4), Postgres URL/TLS handling and pooler settings (AC-14.5, AWS AC-5)."""

from __future__ import annotations

import pytest

from app import db
from app.config import Settings, to_async_database_url, to_sync_database_url

SAFE = {
    "app_env": "production",
    "jwt_secret": "x" * 48,
    "internal_api_token": "y" * 32,
    "cors_origins": "https://app.voiceai.example.com",
}


def test_production_settings_accepted_when_safe() -> None:
    Settings(**SAFE).assert_production_ready()


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"jwt_secret": "dev-insecure-jwt-secret-change-me"}, "JWT_SECRET"),
        ({"jwt_secret": "short"}, "JWT_SECRET"),
        ({"internal_api_token": "dev-internal-token"}, "INTERNAL_API_TOKEN"),
        ({"cors_origins": "*"}, "CORS_ORIGINS"),
    ],
)
def test_insecure_production_settings_refuse_to_start(override: dict, message: str) -> None:
    settings = Settings(**{**SAFE, **override})
    with pytest.raises(RuntimeError, match=message):
        settings.assert_production_ready()


def test_api_refuses_to_start(monkeypatch) -> None:
    from app.main import create_app

    with pytest.raises(RuntimeError, match="insecure production settings"):
        create_app(Settings(**{**SAFE, "jwt_secret": "dev-insecure-jwt-secret-change-me"}))


def test_voice_worker_checks_only_the_internal_token() -> None:
    from app.workers.voice_agent.agent import build_server

    livekit = {"livekit_url": "wss://x.livekit.cloud", "livekit_api_key": "k", "livekit_api_secret": "s"}
    # No JWT_SECRET / CORS_ORIGINS on the voice service: it never issues tokens or serves browsers.
    voice = {"app_env": "production", "internal_api_token": "y" * 32, "cors_origins": "*", **livekit}
    build_server(Settings(**voice))
    with pytest.raises(RuntimeError, match="INTERNAL_API_TOKEN"):
        build_server(Settings(**{**voice, "internal_api_token": "dev-internal-token"}))


def test_development_defaults_are_allowed() -> None:
    Settings(app_env="development").assert_production_ready()


def test_libpq_url_for_both_drivers() -> None:
    url = "postgresql://u:p@db-1.example.internal/app?sslmode=require&channel_binding=require"
    assert to_async_database_url(url) == "postgresql+asyncpg://u:p@db-1.example.internal/app?ssl=require"
    assert to_sync_database_url(url) == (
        "postgresql+psycopg://u:p@db-1.example.internal/app?sslmode=require&channel_binding=require"
    )


def test_rds_verify_full_reaches_both_drivers() -> None:
    """On AWS the URL asks for verify-full; both drivers take the CA bundle from PGSSLROOTCERT (set in the image)."""
    rds = "postgresql://voiceai_app:pw@voiceai-dev.abc.eu-central-1.rds.amazonaws.com:5432/voiceai?sslmode=verify-full"
    assert to_async_database_url(rds).endswith("/voiceai?ssl=verify-full")
    assert to_sync_database_url(rds).endswith("/voiceai?sslmode=verify-full")


def test_pool_sizes_are_configurable_for_connection_budgeting(monkeypatch) -> None:
    captured = {}
    monkeypatch.setattr(db, "create_async_engine", lambda url, **kwargs: captured.setdefault("async", kwargs))
    monkeypatch.setattr(db.sa, "create_engine", lambda url, **kwargs: captured.setdefault("sync", kwargs))
    settings = Settings(_env_file=None, database_url="postgresql://u:p@db/x", db_pool_size=2, db_max_overflow=3)
    db.create_engine_for(settings)
    db.create_sync_engine_for(settings)
    for kind in ("async", "sync"):
        assert (captured[kind]["pool_size"], captured[kind]["max_overflow"]) == (2, 3)


def test_transaction_pooler_disables_prepared_statement_caches(monkeypatch) -> None:
    captured = {}

    def fake_create(url, **kwargs):
        captured["url"], captured["kwargs"] = url, kwargs
        return object()

    monkeypatch.setattr(db, "create_async_engine", fake_create)
    db.create_engine_for(
        Settings(
            database_url="postgresql://u:p@pgbouncer.example.internal/db?sslmode=require", db_pooler_mode="transaction"
        )
    )
    assert "prepared_statement_cache_size=0" in captured["url"]
    assert "ssl=require" in captured["url"]
    assert captured["kwargs"]["connect_args"]["statement_cache_size"] == 0
    name_a = captured["kwargs"]["connect_args"]["prepared_statement_name_func"]()
    name_b = captured["kwargs"]["connect_args"]["prepared_statement_name_func"]()
    assert name_a != name_b  # unique names so pooled connections never collide

    db.create_engine_for(Settings(database_url="postgresql://u:p@db/x", db_pooler_mode="session"))
    assert captured["kwargs"]["connect_args"] == {}


def test_sync_engines_disable_prepared_statements_behind_transaction_pooler(monkeypatch) -> None:
    captured = []
    monkeypatch.setattr(db.sa, "create_engine", lambda url, **kwargs: captured.append((url, kwargs)))
    db.create_sync_engine_for(
        Settings(
            database_url="postgresql://u:p@pgbouncer.example.internal/db?sslmode=require", db_pooler_mode="transaction"
        )
    )
    db.create_sync_engine_for(Settings(database_url="postgresql://u:p@db/x", db_pooler_mode="session"))
    (pooled_url, pooled_kwargs), (_, direct_kwargs) = captured
    assert pooled_url == "postgresql+psycopg://u:p@pgbouncer.example.internal/db?sslmode=require"
    assert pooled_kwargs["connect_args"] == {"prepare_threshold": None}
    assert direct_kwargs["connect_args"] == {}


def test_voice_worker_prewarm_pool_is_bounded() -> None:
    """LiveKit's production default (one idle process per visible CPU) can exhaust memory on a large host."""
    from app.workers.voice_agent.agent import build_server

    base = {**SAFE, "livekit_url": "wss://x.livekit.cloud", "livekit_api_key": "k", "livekit_api_secret": "s"}
    assert build_server(Settings(**base))._num_idle_processes == 2
    assert build_server(Settings(**base, voice_idle_processes=5))._num_idle_processes == 5
