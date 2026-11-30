"""Run the scheduler process.

Documented command: ``python -m app.cli.scheduler``. Registers the explicitly
enabled schedules (none by default) with APScheduler and enqueues jobs through
``JobQueue.enqueue_once`` until SIGTERM/SIGINT. It never executes worker
handlers.

Exit codes: ``0`` graceful stop or no schedule enabled, ``2`` invalid settings
or schedule configuration, ``1`` unrecoverable startup failure. An unavailable
database is not a startup failure: the engine is lazy and ``fire`` retries
infrastructure errors with bounded, interruptible waits.

Settings, URLs, payloads and exception messages are never logged or printed.
The ``apscheduler`` logger can emit tracebacks that contain exception text, so
:func:`configure_logging` silences it (failures are reported by the runner's
listeners as ``exc_class`` only).
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.engine import get_engine, get_sessionmaker
from app.jobs.definitions import register_job_definitions
from app.scheduler.events import log_event
from app.scheduler.runner import SchedulerLike, SchedulerRunner
from app.scheduler.schedules import (
    ScheduleConfigError,
    build_schedules,
    validate_schedule_definitions,
)
from app.worker.signals import install_signal_handlers

LOG_FORMAT = "%(asctime)s level=%(levelname)s logger=%(name)s %(message)s"

logger = logging.getLogger("app.cli.scheduler")


def configure_logging(level: str) -> None:
    """Log to stdout; ``app`` loggers use ``level``, third-party stay at WARNING.

    The ``apscheduler`` logger is cut off (above CRITICAL, no propagation):
    its records may carry tracebacks and exception messages.
    """
    logging.basicConfig(stream=sys.stdout, level=logging.WARNING, format=LOG_FORMAT)
    logging.getLogger("app").setLevel(level)
    apscheduler_logger = logging.getLogger("apscheduler")
    apscheduler_logger.setLevel(logging.CRITICAL + 1)
    apscheduler_logger.propagate = False
    if not any(isinstance(h, logging.NullHandler) for h in apscheduler_logger.handlers):
        apscheduler_logger.addHandler(logging.NullHandler())


def _report_invalid_settings(exc: ValidationError) -> None:
    # Only the field location and message: never ``input`` (may hold secrets).
    for error in exc.errors(include_input=False, include_url=False, include_context=False):
        location = ".".join(str(part) for part in error["loc"]) or "settings"
        print(f"Invalid configuration: {location}: {error['msg']}", file=sys.stderr)


def main(
    *,
    settings: Settings | None = None,
    stop: threading.Event | None = None,
    session_factory: Callable[[], Session] | None = None,
    dispose: Callable[[], None] | None = None,
    install_signals: bool = True,
    scheduler_factory: Callable[[], SchedulerLike] | None = None,
) -> int:
    if settings is None:
        try:
            settings = get_settings()
        except ValidationError as exc:
            _report_invalid_settings(exc)
            return 2
    configure_logging(settings.scheduler_log_level)
    register_job_definitions()
    try:
        definitions = build_schedules(settings)
        validate_schedule_definitions(definitions)
    except ScheduleConfigError:
        print("Invalid scheduler configuration", file=sys.stderr)
        return 2
    if not definitions:
        log_event(logger, "no_schedules_enabled")
        return 0
    # Engine/sessionmaker are lazy: no connection is opened here.
    if session_factory is None:
        session_factory = get_sessionmaker()
        if dispose is None:
            dispose = get_engine().dispose
    stop_event = stop if stop is not None else threading.Event()
    try:
        restore = install_signal_handlers(stop_event) if install_signals else None
    except Exception as exc:
        log_event(logger, "scheduler_startup_failed", logging.ERROR, exc_class=type(exc).__name__)
        if dispose is not None:
            try:
                dispose()
            except Exception:  # noqa: S110 - cleanup must not mask the exit code
                pass
        return 1
    try:
        return SchedulerRunner(
            settings,
            definitions,
            session_factory=session_factory,
            stop=stop_event,
            dispose=dispose,
            scheduler_factory=scheduler_factory,
        ).run()
    finally:
        if restore is not None:
            restore()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
