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
Invalid settings report only allow-listed field names.

Shutdown guarantees: the runner's shutdown timeout bounds only the cooperative
stop sequence, not process termination (a blocked executor thread keeps the
interpreter alive); the effective bound in Docker is ``stop_grace_period``
followed by SIGKILL. See ``app.scheduler.runner``.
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


_UNKNOWN_FIELD = "<unknown>"
_SETTINGS_FIELDS = frozenset(Settings.model_fields)


def _report_invalid_settings(exc: ValidationError) -> None:
    """Print a fixed message and only allow-listed ``Settings`` field names.

    Pydantic messages, inputs and context (custom validators may embed values)
    are never printed; names outside the model are reported as a generic marker.
    """
    names: set[str] = set()
    for error in exc.errors(include_input=False, include_url=False, include_context=False):
        first = str(error["loc"][0]) if error["loc"] else ""
        names.add(first if first in _SETTINGS_FIELDS else _UNKNOWN_FIELD)
    print(f"Invalid scheduler settings; fields: {', '.join(sorted(names))}", file=sys.stderr)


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
    stop_event = stop if stop is not None else threading.Event()
    restore: Callable[[], None] | None = None
    dispose_fn = dispose
    handed_off = False  # once the runner runs, it owns disposal
    try:
        try:
            restore = install_signal_handlers(stop_event) if install_signals else None
            # Engine/sessionmaker are lazy: no connection is opened here.
            resolved_factory = session_factory
            if resolved_factory is None:
                if dispose_fn is None:
                    dispose_fn = get_engine().dispose
                resolved_factory = get_sessionmaker()
            runner = SchedulerRunner(
                settings,
                definitions,
                session_factory=resolved_factory,
                stop=stop_event,
                dispose=dispose_fn,
                scheduler_factory=scheduler_factory,
            )
        except Exception as exc:
            log_event(
                logger, "scheduler_startup_failed", logging.ERROR, exc_class=type(exc).__name__
            )
            return 1
        handed_off = True
        return runner.run()
    finally:
        if restore is not None:
            restore()
        if not handed_off and dispose_fn is not None:
            try:
                dispose_fn()
            except Exception:  # noqa: S110 - cleanup must not mask the exit code
                pass


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
