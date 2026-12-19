from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request, Response
from sqlalchemy import text

from app.telemetry import current as current_telemetry
from app.telemetry import health as export_health

router = APIRouter(tags=["health"])


async def _check_database(request: Request) -> str:
    try:
        async with request.app.state.engine.connect() as conn:
            await asyncio.wait_for(conn.execute(text("SELECT 1")), timeout=3)
        return "ok"
    except Exception:
        return "error"


async def _check_redis(request: Request) -> str:
    try:
        await asyncio.wait_for(request.app.state.redis.ping(), timeout=3)
        return "ok"
    except Exception:
        return "error"


def _check_realtime(request: Request) -> str:
    """The pub/sub relay task must be alive, or this process's WebSocket clients silently miss events."""
    task = getattr(request.app.state, "subscriber_task", None)
    return "ok" if task is not None and not task.done() else "error"


def _telemetry_state() -> str:
    """off | starting | ok | failing. Informational only: a broken collector must never take the API out of service."""
    telemetry = current_telemetry()
    if telemetry is None or not telemetry.enabled:
        return export_health.OFF
    return export_health.current.state()


@router.get("/api/health/live")
async def live() -> dict:
    """Liveness: the process and its event loop answer. Deliberately checks no dependency: a database or Redis outage
    must make pods unready (no traffic), never restart them (Kubernetes livenessProbe; readiness uses /api/health)."""
    return {"status": "alive"}


@router.get("/api/health")
async def health(request: Request, response: Response) -> dict:
    database, redis = await asyncio.gather(_check_database(request), _check_redis(request))
    realtime = _check_realtime(request)
    ok = database == "ok" and redis == "ok" and realtime == "ok"
    response.status_code = 200 if ok else 503
    return {
        "status": "ok" if ok else "degraded",
        "database": database,
        "redis": redis,
        "realtime": realtime,
        "telemetry": _telemetry_state(),
        "process_id": request.app.state.process_id,
        # Which release answered: deployment verification compares it with the release it expects, so a gate cannot
        # pass on pods of the previous release (behind the load balancer every replica must report the new one).
        "release": request.app.state.settings.app_release,
    }
