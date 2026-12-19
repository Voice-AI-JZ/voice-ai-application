from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

import sqlalchemy as sa
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings


def create_engine_for(settings: Settings) -> AsyncEngine:
    url = settings.async_database_url
    connect_args: dict = {}
    if settings.db_pooler_mode == "transaction":
        # A PgBouncer-style pooler in transaction mode cannot keep prepared statements between transactions.
        url += ("&" if "?" in url else "?") + "prepared_statement_cache_size=0"
        connect_args = {
            "statement_cache_size": 0,
            "prepared_statement_name_func": lambda: f"__asyncpg_{uuid4()}__",
        }
    # hide_parameters: an exception's text (logs, traces) must not repeat a caller's name, e-mail or phone number.
    return create_async_engine(
        url,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        connect_args=connect_args,
        hide_parameters=True,
    )


def create_sync_engine_for(settings: Settings, **kwargs) -> sa.Engine:
    """psycopg engine for workers, scripts and Alembic.

    psycopg 3 switches to server-side prepared statements after a few repeats; a transaction-mode pooler (PgBouncer)
    may route the next execution to another server connection where they do not exist.
    """
    connect_args = {"prepare_threshold": None} if settings.db_pooler_mode == "transaction" else {}
    kwargs.setdefault("pool_size", settings.db_pool_size)
    kwargs.setdefault("max_overflow", settings.db_max_overflow)
    return sa.create_engine(
        settings.sync_database_url, pool_pre_ping=True, connect_args=connect_args, hide_parameters=True, **kwargs
    )


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessionmaker() as session:
        yield session
