"""Vital signs of a process: memory, CPU, event-loop lag and whether its background loops are alive.

Kubernetes kills a container at its memory limit (OOMKilled), and an asyncio service with a blocked event loop answers
nothing while looking "up". Background loops (deadline sweeper, reaper, pub/sub relay, dispatcher) swallow their
exceptions and go on by design; `heartbeats` makes a loop that only fails, or no longer runs, visible.
"""

from __future__ import annotations

import asyncio
import threading
import time

from opentelemetry import metrics

meter = metrics.get_meter("voiceai.runtime")

event_loop_lag = meter.create_histogram(
    "voiceai.event_loop.lag", unit="s", description="How late a 1 s timer fires: time the event loop was blocked"
)
background_errors = meter.create_counter(
    "voiceai.background.errors", unit="{error}", description="Failed iterations of background loops, by task"
)

_process = None
_process_metrics_registered = False


def register_process_metrics() -> None:
    """Once per process, after the MeterProvider is installed."""
    global _process_metrics_registered
    if _process_metrics_registered:
        return
    _process_metrics_registered = True

    def process():
        global _process
        if _process is None:
            import psutil

            _process = psutil.Process()
        return _process

    def memory(_options):
        try:
            yield metrics.Observation(process().memory_info().rss)
        except Exception:
            return

    def cpu(_options):
        try:
            times = process().cpu_times()
        except Exception:
            return
        yield metrics.Observation(times.user, {"cpu.mode": "user"})
        yield metrics.Observation(times.system, {"cpu.mode": "system"})

    meter.create_observable_gauge(
        "process.memory.usage", callbacks=[memory], unit="By", description="Resident memory of this process"
    )
    meter.create_observable_counter(
        "process.cpu.time", callbacks=[cpu], unit="s", description="CPU time used by this process"
    )


class Heartbeats:
    """`beat(task)` after a successful iteration, `failed(task)` after a failed one. The gauge grows while a loop only
    fails or hangs; a loop that died with its process disappears together with the process's other series."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_success: dict[str, float] = {}

    def started(self, task: str) -> None:
        """Arms the gauge before the first iteration, so a loop that never succeeds is visible as well."""
        with self._lock:
            self._last_success.setdefault(task, time.monotonic())

    def beat(self, task: str) -> None:
        with self._lock:
            self._last_success[task] = time.monotonic()

    def failed(self, task: str) -> None:
        background_errors.add(1, {"task": task})
        self.started(task)

    def stopped(self, task: str) -> None:
        with self._lock:
            self._last_success.pop(task, None)

    def ages(self) -> dict[str, float]:
        now = time.monotonic()
        with self._lock:
            return {task: now - at for task, at in self._last_success.items()}


heartbeats = Heartbeats()


def _observe_ages(_options):
    for task, age in heartbeats.ages().items():
        yield metrics.Observation(age, {"task": task})


meter.create_observable_gauge(
    "voiceai.background.last_success_age",
    callbacks=[_observe_ages],
    unit="s",
    description="Seconds since a background loop last completed an iteration successfully, by task",
)


async def monitor_event_loop(interval_s: float = 1.0) -> None:
    """Runs for the life of the process (cancelled at shutdown)."""
    loop = asyncio.get_running_loop()
    while True:
        due = loop.time() + interval_s
        await asyncio.sleep(interval_s)
        event_loop_lag.record(max(0.0, loop.time() - due))
