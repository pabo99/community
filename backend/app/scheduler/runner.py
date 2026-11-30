"""Scheduler process runner (M1-12c): APScheduler as a job *producer* only.

:class:`SchedulerRunner` owns the lifecycle of one APScheduler
``BackgroundScheduler``: build, register the explicitly enabled schedules, start,
block until ``stop`` is set, then run a cooperative shutdown whose wait is capped
by ``scheduler_shutdown_timeout_seconds`` and release resources. That timeout
bounds only this cooperative sequence, not process termination: a blocked
executor thread can keep the interpreter alive, and the effective bound in
Docker is ``stop_grace_period`` followed by SIGKILL. Importing this module
creates no scheduler, engine, thread or
database connection; everything happens inside :meth:`SchedulerRunner.run`.

Producer-only boundary
    The registered job callable only calls :func:`app.scheduler.enqueue.fire`,
    which inserts through ``JobQueue.enqueue_once``. Worker handlers are never
    imported or executed here; the worker process executes the jobs.

Scheduler configuration
    UTC timezone, an in-memory job store (the code is the source of truth, there
    is no persisted APScheduler state and no catch-up of missed slots after a
    restart), a ``ThreadPoolExecutor`` with two threads (the work is one INSERT),
    ``coalesce=True`` and ``max_instances=1``. Triggers and per-job options come
    from the schedule registry (:func:`build_trigger`, :func:`job_options`).

Shutdown
    After ``stop`` is set the runner logs ``scheduler_stopping`` (always from the
    calling thread, never from a signal handler) and calls
    ``shutdown(wait=True)`` so an in-flight ``fire`` can finish. Because ``stop``
    is set, ``fire`` aborts its retry waits cooperatively, which bounds that wait.
    APScheduler 3.x ``shutdown`` has no timeout, so the call runs in a helper
    thread that is joined for at most ``SCHEDULER_SHUTDOWN_TIMEOUT_SECONDS``. On
    timeout ``scheduler_shutdown_timeout`` is logged and the runner proceeds to
    cleanup and returns 0: an abandoned in-flight enqueue is safe because
    ``enqueue_once`` is idempotent per slot key and missed slots are not
    recovered anyway.

Logging
    Only allow-listed fields are emitted. Exception messages, tracebacks,
    payloads and URLs are never logged: failures report ``exc_class`` only.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol

from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_MAX_INSTANCES,
    EVENT_JOB_MISSED,
)
from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy.orm import Session

from app.config import Settings
from app.scheduler.enqueue import FireOutcome, fire, utcnow
from app.scheduler.events import log_event
from app.scheduler.schedules import (
    ScheduleDefinition,
    build_trigger,
    job_options,
)

logger = logging.getLogger("app.scheduler.runner")

_EXECUTOR_THREADS = 2
_LISTENER_MASK = EVENT_JOB_MISSED | EVENT_JOB_MAX_INSTANCES | EVENT_JOB_ERROR


class SchedulerLike(Protocol):
    """The subset of the APScheduler scheduler API used by the runner."""

    def add_job(self, func: Callable[[], object], *args: Any, **kwargs: Any) -> Any: ...

    def add_listener(self, callback: Callable[[Any], None], mask: int = ...) -> None: ...

    def start(self, paused: bool = ...) -> None: ...

    def shutdown(self, wait: bool = ...) -> None: ...


def build_scheduler() -> BackgroundScheduler:
    """Create the production scheduler (UTC, in-memory store, two threads)."""
    return BackgroundScheduler(
        timezone=UTC,
        jobstores={"default": MemoryJobStore()},
        executors={"default": ThreadPoolExecutor(max_workers=_EXECUTOR_THREADS)},
        job_defaults={"coalesce": True, "max_instances": 1},
    )


class SchedulerRunner:
    """Run the registered schedules until ``stop`` is set. See module docstring."""

    def __init__(
        self,
        settings: Settings,
        definitions: tuple[ScheduleDefinition, ...],
        *,
        session_factory: Callable[[], Session],
        stop: threading.Event,
        dispose: Callable[[], None] | None = None,
        scheduler_factory: Callable[[], SchedulerLike] | None = None,
        now_fn: Callable[[], datetime] = utcnow,
        wait: Callable[[float], bool] | None = None,
    ) -> None:
        self._settings = settings
        self._definitions = definitions
        self._session_factory = session_factory
        self._stop = stop
        self._dispose = dispose
        self._scheduler_factory = scheduler_factory or build_scheduler
        self._now_fn = now_fn
        self._wait = wait

    def make_job(self, definition: ScheduleDefinition) -> Callable[[], FireOutcome]:
        """Return the thin callable APScheduler invokes for ``definition``.

        It calls the existing ``fire`` and never raises.
        """

        def job() -> FireOutcome:
            try:
                return fire(
                    definition,
                    session_factory=self._session_factory,
                    stop=self._stop,
                    now_fn=self._now_fn,
                    wait=self._wait,
                    base_delay_s=self._settings.scheduler_db_retry_base_seconds,
                    cap_delay_s=self._settings.scheduler_db_retry_cap_seconds,
                    max_attempts=self._settings.scheduler_enqueue_max_attempts,
                )
            except Exception as exc:  # fire() never raises; defensive boundary
                log_event(
                    logger,
                    "job_callback_error",
                    logging.ERROR,
                    schedule_id=definition.id,
                    exc_class=type(exc).__name__,
                )
                return FireOutcome.ERROR

        return job

    def register_jobs(self, scheduler: SchedulerLike) -> None:
        """Register every definition using only the registry helpers."""
        for definition in self._definitions:
            scheduler.add_job(
                self.make_job(definition),
                trigger=build_trigger(definition),
                **job_options(definition),
            )
            log_event(
                logger,
                "schedule_registered",
                schedule_id=definition.id,
                job_type=definition.job_type,
                interval_s=definition.interval_seconds,
            )

    def run(self) -> int:
        """Start, block until ``stop``, shut down. Returns the process exit code."""
        scheduler: SchedulerLike | None = None
        start_attempted = False
        started = False
        # Success-flag pattern: cleanup also runs for BaseException (for example a
        # KeyboardInterrupt from a second signal), which then keeps propagating.
        try:
            try:
                scheduler = self._scheduler_factory()
                scheduler.add_listener(_on_scheduler_event, _LISTENER_MASK)
                self.register_jobs(scheduler)
                start_attempted = True  # a failing start() may leave threads behind
                scheduler.start()
                started = True
                log_event(logger, "scheduler_started", count=len(self._definitions))
            except Exception as exc:
                log_event(
                    logger,
                    "scheduler_startup_failed",
                    logging.ERROR,
                    exc_class=type(exc).__name__,
                )
        finally:
            if not started:
                if start_attempted and scheduler is not None:
                    _shutdown_quietly(scheduler)
                self._dispose_resources()
        if not started:
            return 1
        assert scheduler is not None  # noqa: S101 - set above; the failure path returned
        try:
            self._stop.wait()
        finally:
            code = self._shutdown(scheduler)
        return code

    def _shutdown(self, scheduler: SchedulerLike) -> int:
        log_event(logger, "scheduler_stopping")
        done = threading.Event()

        def target() -> None:
            try:
                scheduler.shutdown(wait=True)
            except Exception:  # noqa: S110 - already stopped or failing; nothing to report
                pass
            finally:
                done.set()

        helper = threading.Thread(target=target, name="scheduler-shutdown", daemon=True)
        helper.start()
        helper.join(self._settings.scheduler_shutdown_timeout_seconds)
        if not done.is_set():
            log_event(logger, "scheduler_shutdown_timeout", logging.WARNING)
        self._dispose_resources()
        log_event(logger, "scheduler_stopped")
        return 0

    def _dispose_resources(self) -> None:
        if self._dispose is None:
            return
        try:
            self._dispose()
        except Exception:  # noqa: S110 - cleanup must not mask the exit code
            return


def _shutdown_quietly(scheduler: SchedulerLike) -> None:
    try:
        scheduler.shutdown(wait=False)
    except Exception:  # noqa: S110
        return


def _on_scheduler_event(event: Any) -> None:
    """APScheduler listener: bounded events only (job id, exception class)."""
    try:
        code = event.code
        schedule_id = getattr(event, "job_id", None)
        if code == EVENT_JOB_MISSED:
            log_event(logger, "job_missed_by_scheduler", logging.WARNING, schedule_id=schedule_id)
        elif code == EVENT_JOB_MAX_INSTANCES:
            log_event(logger, "job_skipped_max_instances", logging.WARNING, schedule_id=schedule_id)
        elif code == EVENT_JOB_ERROR:
            exception = getattr(event, "exception", None)
            log_event(
                logger,
                "job_callback_error",
                logging.ERROR,
                schedule_id=schedule_id,
                exc_class=type(exception).__name__ if exception is not None else None,
            )
    except Exception:  # noqa: S110 - a listener must never break the scheduler
        return
