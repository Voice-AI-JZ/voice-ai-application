"""Run the local backend stack as separate OS processes with prefixed, interleaved logs.

    uv run python -m app.scripts.devstack            # development database, real embeddings
    uv run python -m app.scripts.devstack --e2e      # fresh voiceai_e2e database, everything mocked except LiveKit

Two FastAPI processes always run (ports 8000 and 8001) so cross-process WebSocket routing is exercised locally;
put the nginx load balancer in front with `docker compose --profile lb up -d nginx` (port 58080).
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import sqlalchemy as sa

BACKEND_DIR = Path(__file__).resolve().parents[2]

E2E_ENV = {
    "APP_ENV": "development",
    "DATABASE_URL": "postgresql://voiceai:voiceai@127.0.0.1:55432/voiceai_e2e",
    "REDIS_URL": "redis://127.0.0.1:46379/14",
    "LLM_PROVIDER": "mock",
    "EMBEDDING_PROVIDER": "mock",
    "VOICE_LLM_PROVIDER": "mock",
    "S3_KEY_PREFIX": "documents/e2e/",
    "CORS_ORIGINS": "http://localhost:5173,http://127.0.0.1:5173,http://localhost:5174,http://127.0.0.1:5174",
}


LOCAL_OTLP_ENDPOINT = "http://127.0.0.1:4318"  # the grafana/otel-lgtm container (docker compose up -d observability)


def telemetry_env(env: dict[str, str]) -> str:
    """Point the processes at the local collector when it answers; say so either way. An explicit
    OTEL_EXPORTER_OTLP_ENDPOINT in the environment is left alone."""
    import socket

    if env.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return f"telemetry -> {env['OTEL_EXPORTER_OTLP_ENDPOINT']} (from the environment)"
    try:
        with socket.create_connection(("127.0.0.1", 4318), timeout=0.5):
            pass
    except OSError:
        return "telemetry off: nothing listens on 127.0.0.1:4318 (start it with `docker compose up -d observability`)"
    env["OTEL_EXPORTER_OTLP_ENDPOINT"] = LOCAL_OTLP_ENDPOINT
    env.setdefault("DEPLOYMENT_ENVIRONMENT", "local")
    return f"telemetry -> {LOCAL_OTLP_ENDPOINT} (Grafana at http://127.0.0.1:3000)"


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


def _python(*args: str) -> list[str]:
    return [sys.executable, *args]


def build_processes(args: argparse.Namespace) -> list[tuple[str, list[str]]]:
    def api(port: int) -> list[str]:  # same keep-alive as production (see the Dockerfile)
        server = ("-m", "uvicorn", "app.main:app", "--host", args.host, "--port", str(port))
        return _python(*server, "--timeout-keep-alive", "75")

    procs: list[tuple[str, list[str]]] = [("api-a", api(8000)), ("api-b", api(8001))]
    if not args.no_workers:
        if _has_module("app.workers.dispatcher"):
            procs.append(("dispatcher", _python("-m", "app.workers.dispatcher")))
        if _has_module("app.workers.celery_app"):
            procs.append(
                (
                    "ingestion",
                    _python(
                        "-m",
                        "celery",
                        "-A",
                        "app.workers.celery_app",
                        "worker",
                        "-Q",
                        "ingestion",
                        "--pool=solo" if os.name == "nt" else "--concurrency=2",
                        "--loglevel=INFO",
                    ),
                )
            )
        if args.voice and _has_module("app.workers.voice_agent"):
            procs.append(("voice", _python("-m", "app.workers.voice_agent", "start")))
    return procs


def reset_database(env: dict[str, str]) -> None:
    from app.config import to_sync_database_url

    url = to_sync_database_url(env["DATABASE_URL"])
    assert url.endswith("/voiceai_e2e"), "refusing to reset a non-e2e database"
    engine = sa.create_engine(url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(sa.text("CREATE SCHEMA public"))
    engine.dispose()
    subprocess.run(_python("-m", "alembic", "upgrade", "head"), cwd=BACKEND_DIR, env=env, check=True)
    if _has_module("app.scripts.seed"):
        subprocess.run(_python("-m", "app.scripts.seed", "--with-slots"), cwd=BACKEND_DIR, env=env, check=True)
    import redis

    redis.Redis.from_url(env["REDIS_URL"]).flushdb()


def _pump(name: str, stream) -> None:
    for line in iter(stream.readline, ""):
        sys.stdout.write(f"[{name}] {line}")
        sys.stdout.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--e2e", action="store_true", help="reset + seed the e2e database and mock LLM/embeddings")
    parser.add_argument("--no-workers", action="store_true", help="only start the two FastAPI processes")
    parser.add_argument("--voice", action="store_true", help="also start the LiveKit voice worker")
    parser.add_argument(
        "--live", action="store_true", help="with --e2e: use the real gpt-6-luna and OpenAI embeddings (paid)"
    )
    parser.add_argument(
        "--host", default="127.0.0.1", help="bind address; use 0.0.0.0 when the nginx container load-balances"
    )
    args = parser.parse_args()

    # The APIs upload the seeded demo businesses' documents once (app/services/demo_documents.py).
    env = {"SEED_DEMO_DOCUMENTS": "true", **os.environ, "PYTHONUNBUFFERED": "1"}
    if args.e2e:
        env.update(E2E_ENV)
        if args.live:
            env.update({"LLM_PROVIDER": "openai", "EMBEDDING_PROVIDER": "openai", "VOICE_LLM_PROVIDER": "openai"})
        reset_database(env)
    print(f"[devstack] {telemetry_env(env)}", flush=True)

    children: list[subprocess.Popen] = []
    for name, cmd in build_processes(args):
        proc = subprocess.Popen(
            cmd,
            cwd=BACKEND_DIR,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        threading.Thread(target=_pump, args=(name, proc.stdout), daemon=True).start()
        children.append(proc)
        print(f"[devstack] started {name} (pid {proc.pid})", flush=True)

    try:
        while all(p.poll() is None for p in children):
            time.sleep(0.5)
        print("[devstack] a process exited; stopping the stack", flush=True)
    except KeyboardInterrupt:
        print("[devstack] stopping", flush=True)
    finally:
        for p in children:
            if p.poll() is None:
                p.terminate()
        for p in children:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        sys.exit(1 if any(p.returncode not in (0, None, 1, -15) for p in children) else 0)


if __name__ == "__main__":
    main()
