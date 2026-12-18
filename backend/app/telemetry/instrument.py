"""Library instrumentation: FastAPI, SQLAlchemy, Redis, Celery, httpx, botocore.

Each helper is idempotent and swallows its own failures: a broken instrumentation must never stop a service.
SQLAlchemy engines are instrumented one by one (`instrument_engine`): the package's global instrumentor refuses
SQLAlchemy 2.1 and logs an ERROR at every start. Every process that creates an engine must call it."""

from __future__ import annotations

import logging
import weakref
from typing import Any

from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
from opentelemetry.instrumentation.celery import CeleryInstrumentor
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.sqlalchemy import __version__ as _sqlalchemy_instr_version
from opentelemetry.instrumentation.sqlalchemy.engine import EngineTracer
from opentelemetry.metrics import get_meter
from opentelemetry.trace import get_tracer

logger = logging.getLogger(__name__)

HEALTH_EXCLUDED_URLS = "/api/health"  # (prefix: also /api/health/live) probes and the ALB poll it; would drown the rest


def _once(instrumentor, **kwargs: Any) -> None:
    if getattr(instrumentor, "_is_instrumented_by_opentelemetry", False):
        return
    try:
        instrumentor.instrument(**kwargs)
    except Exception:
        logger.exception("Could not instrument with %s", type(instrumentor).__name__)


def instrument_process() -> None:
    """Patches shared by every process: Redis (commands sanitised), httpx (voice → api, OpenAI), S3 via botocore."""
    _once(RedisInstrumentor())
    _once(HTTPXClientInstrumentor())
    _once(BotocoreInstrumentor())


def instrument_celery() -> None:
    """Publisher and worker side (task spans, `traceparent` carried in the message headers)."""
    _once(CeleryInstrumentor())


def instrument_fastapi(app) -> None:
    if getattr(app, "_is_instrumented_by_opentelemetry", False):
        return
    try:
        FastAPIInstrumentor.instrument_app(
            app, excluded_urls=HEALTH_EXCLUDED_URLS, exclude_spans=["receive", "send"]
        )
    except Exception:
        logger.exception("Could not instrument the FastAPI app")


_instrumented_engines: weakref.WeakSet = weakref.WeakSet()
_connections_usage = None


def instrument_engine(engine) -> None:
    """Query spans (`db.query.text` without parameters, `db.operation.name`) for one sync or async engine."""
    global _connections_usage
    sync_engine = getattr(engine, "sync_engine", engine)
    if sync_engine in _instrumented_engines:
        return
    try:
        tracer = get_tracer("opentelemetry.instrumentation.sqlalchemy", _sqlalchemy_instr_version)
        if _connections_usage is None:
            meter = get_meter("opentelemetry.instrumentation.sqlalchemy", _sqlalchemy_instr_version)
            _connections_usage = meter.create_up_down_counter(
                "db.client.connections.usage", unit="connections", description="Connections in use / idle"
            )
        EngineTracer(tracer, sync_engine, _connections_usage, enable_commenter=False)
        _instrumented_engines.add(sync_engine)
    except Exception:
        logger.exception("Could not instrument the SQLAlchemy engine")
