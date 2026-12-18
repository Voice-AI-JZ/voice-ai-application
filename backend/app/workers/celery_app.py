"""Celery application. Redis is the broker; job state lives in Postgres, so no result backend is needed.

    celery -A app.workers.celery_app worker -Q ingestion --loglevel=INFO            (Linux)
    celery -A app.workers.celery_app worker -Q ingestion --pool=solo --loglevel=INFO (Windows dev)
"""

from __future__ import annotations

import ssl

from celery import Celery
from celery.signals import worker_init, worker_process_init, worker_process_shutdown

from app.config import get_settings

INGESTION_QUEUE = "ingestion"
TASK_TIME_LIMIT_S = 1800
# Must exceed the longest task (hard time limit) plus the longest retry countdown; otherwise the Redis transport
# redelivers a task that is still running. A killed worker's task reappears after this delay.
VISIBILITY_TIMEOUT_S = 3600

settings = get_settings()



def broker_ssl_options(url: str) -> dict | None:
    """kombu refuses a `rediss://` broker URL without explicit certificate requirements; ElastiCache (in-transit
    encryption) presents an Amazon-issued certificate that the system trust store verifies."""
    return {"ssl_cert_reqs": ssl.CERT_REQUIRED} if url.startswith("rediss://") else None


celery_app = Celery("voiceai", broker=settings.broker_url, include=["app.workers.ingestion"])
celery_app.conf.update(
    broker_use_ssl=broker_ssl_options(settings.broker_url),
    task_default_queue=INGESTION_QUEUE,
    task_serializer="json",
    accept_content=["json"],
    task_ignore_result=True,
    # Acknowledge only after the task finishes so a crashed worker's job is redelivered.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    # With late acks a task running during a broker outage would otherwise be delivered twice (once by the
    # original worker that finishes it, once by redelivery); cancel it so the redelivery is the only run.
    worker_cancel_long_running_tasks_on_connection_loss=True,
    worker_prefetch_multiplier=1,
    broker_transport_options={
        "visibility_timeout": VISIBILITY_TIMEOUT_S,
        "socket_timeout": 30,
        "socket_connect_timeout": 5,
        "socket_keepalive": True,
        "retry_on_timeout": True,
        "health_check_interval": 30,
    },
    broker_connection_retry_on_startup=True,
    broker_connection_max_retries=None,  # keep reconnecting forever instead of exiting the worker
    task_time_limit=TASK_TIME_LIMIT_S,
    task_soft_time_limit=1500,
    # Keep our root handlers (console with trace ids, OTLP export) instead of Celery's own root logger setup.
    worker_hijack_root_logger=False,
)

app = celery_app  # `celery -A app.workers.celery_app` looks for `app` or `celery`


@worker_init.connect(weak=False)
def _console_logging_in_parent(**_kwargs) -> None:
    """The prefork parent only supervises; it gets console logging, not an SDK (its pid would otherwise be shared
    with the children's telemetry identity)."""
    from app.telemetry.setup import install_console_logging

    install_console_logging()


@worker_process_init.connect(weak=False)
def _telemetry_in_worker_process(**_kwargs) -> None:
    """One OpenTelemetry SDK per task process (prefork child, or the main process with --pool=solo): the batch
    exporters run background threads, which must be created in the process that uses them."""
    from app.telemetry import configure, instrument

    configure("ingestion", settings)
    instrument.instrument_process()
    instrument.instrument_celery()


@worker_process_shutdown.connect(weak=False)
def _flush_telemetry_of_worker_process(**_kwargs) -> None:
    """A prefork child leaves through os._exit, which skips atexit: without this its last spans and metrics are lost."""
    from app.telemetry import shutdown

    shutdown()
