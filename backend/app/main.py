from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from uuid import uuid4

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    admin,
    auth,
    business,
    calls,
    documents,
    handoff,
    health,
    internal_calls,
    knowledge,
    me,
    receptionist,
    webhooks,
)
from app.config import Settings, get_settings
from app.db import create_engine_for, create_sessionmaker
from app.errors import install_error_handlers
from app.realtime import gateway
from app.realtime.registry import ConnectionRegistry
from app.redis_client import make_async_redis
from app.services.calls import reap_stale_calls
from app.services.demo_documents import seed_demo_documents
from app.services.handoff import HandoffService, call_end_hook
from app.services.livekit_service import RoomService
from app.services.storage import S3Storage
from app.telemetry import configure as configure_telemetry
from app.telemetry import instrument as otel
from app.telemetry.runtime import heartbeats, monitor_event_loop

logger = logging.getLogger("voiceai")


async def _sweep_deadlines(app: FastAPI) -> None:
    """Every process sweeps expired handoff deadlines; Redis ZREM ensures each one is handled exactly once."""
    while True:
        try:
            await HandoffService(app.state).sweep_expired()
            heartbeats.beat("deadline_sweeper")
        except asyncio.CancelledError:
            raise
        except Exception:
            heartbeats.failed("deadline_sweeper")
            logger.exception("Deadline sweeper iteration failed")
        await asyncio.sleep(1)


async def _reap_stale_calls(app: FastAPI) -> None:
    """Periodically ends calls that outlived their maximum duration or lost their Redis state (one process at a
    time, via a Redis lock)."""
    heartbeats.started("call_reaper")
    while True:
        await asyncio.sleep(app.state.settings.call_reaper_interval_s)
        try:
            await reap_stale_calls(app.state)
            heartbeats.beat("call_reaper")
        except asyncio.CancelledError:
            raise
        except Exception:
            heartbeats.failed("call_reaper")
            logger.exception("Stale-call reaper iteration failed")


async def _seed_demo_documents(app: FastAPI) -> None:
    """SEED_DEMO_DOCUMENTS (non-production): upload the demo businesses' bundled documents. Never fails the API."""
    try:
        storage = getattr(app.state, "storage", None) or S3Storage(app.state.settings)
        app.state.storage = storage
        uploaded = await seed_demo_documents(app.state.engine, app.state.sessionmaker, storage, app.state.settings)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Demo documents could not be uploaded")
        return
    if uploaded is None:
        logger.info("Demo documents: another API process is uploading them")
    elif any(uploaded.values()):
        logger.info("Demo documents uploaded: %s", ", ".join(f"{k} +{v}" for k, v in uploaded.items() if v))


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    settings.assert_production_ready()
    # Telemetry first: it also installs the root console handler (uvicorn only configures its own loggers; without
    # it the app's INFO lines never reach the deployment logs) and the OTLP log handler when an endpoint is set.
    configure_telemetry("api", settings)
    otel.instrument_process()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Everything here is per OS process: each FastAPI process gets its own id, pools and (later) socket registry.
        app.state.settings = settings
        app.state.process_id = uuid4().hex
        app.state.engine = create_engine_for(settings)
        otel.instrument_engine(app.state.engine)
        app.state.sessionmaker = create_sessionmaker(app.state.engine)
        app.state.redis = make_async_redis(settings.redis_url)
        app.state.room_service = RoomService(settings)
        app.state.call_end_hooks = [call_end_hook]  # release the receptionist, notify the voice session
        # Live sockets owned by this process, plus the subscriber relaying Redis pub/sub events to them.
        app.state.connections = ConnectionRegistry()
        subscriber_ready = asyncio.Event()
        subscriber = asyncio.create_task(gateway.run_subscriber(app, subscriber_ready))
        app.state.subscriber_task = subscriber  # /api/health reports whether the relay is alive
        with suppress(TimeoutError):
            await asyncio.wait_for(subscriber_ready.wait(), timeout=5)
        background = [
            subscriber,
            asyncio.create_task(_sweep_deadlines(app)),
            asyncio.create_task(_reap_stale_calls(app)),
            asyncio.create_task(monitor_event_loop()),
        ]
        if settings.seed_demo_documents:
            background.append(asyncio.create_task(_seed_demo_documents(app)))
        logger.info("FastAPI process %s started", app.state.process_id)
        try:
            yield
        finally:
            for task in background:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            for name in ("deadline_sweeper", "call_reaper", "realtime_subscriber"):
                heartbeats.stopped(name)
            await app.state.redis.aclose()
            await app.state.engine.dispose()

    app = FastAPI(title="Voice-AI Receptionist API", version="0.1.0", lifespan=lifespan)
    install_error_handlers(app)  # before CORS, so that error responses carry its headers
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    for module in (health, auth, admin, me, business, receptionist, calls, internal_calls, handoff, webhooks):
        app.include_router(module.router)
    app.include_router(documents.business_router)
    app.include_router(documents.receptionist_router)
    app.include_router(gateway.router)
    app.include_router(gateway.internal_router)
    app.include_router(knowledge.router)
    app.include_router(knowledge.internal_router)
    otel.instrument_fastapi(app)  # server spans + http.server.request.duration per route; /api/health excluded
    return app


app = create_app()
