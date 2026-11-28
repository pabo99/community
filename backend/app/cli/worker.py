"""Run the job worker process.

Documented command: ``python -m app.cli.worker`` (the Compose ``worker``
service). Claims jobs from the PostgreSQL queue and dispatches them to the
registered handlers until SIGTERM/SIGINT. See README "Worker".

Exit codes: ``0`` graceful stop, ``2`` invalid configuration or handler
registration. Settings, URLs and credentials are never logged or printed.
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
from app.worker.events import log_event
from app.worker.handlers import HandlerRegistrationError, build_handler_registry, validate_registry
from app.worker.runner import Worker, WorkerConfig
from app.worker.signals import install_signal_handlers

LOG_FORMAT = "%(asctime)s level=%(levelname)s logger=%(name)s %(message)s"


def configure_logging(level: str) -> None:
    """Log to stdout; ``app`` loggers use ``level``, third-party stay at WARNING."""
    logging.basicConfig(stream=sys.stdout, level=logging.WARNING, format=LOG_FORMAT)
    logging.getLogger("app").setLevel(level)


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
) -> int:
    if settings is None:
        try:
            settings = get_settings()
        except ValidationError as exc:
            _report_invalid_settings(exc)
            return 2

    configure_logging(settings.worker_log_level)
    logger = logging.getLogger("app.worker")

    register_job_definitions()
    registry = build_handler_registry()
    try:
        missing = validate_registry(registry)
    except HandlerRegistrationError as exc:
        print(f"Invalid worker registration: {exc}", file=sys.stderr)
        return 2
    for job_type in missing:
        log_event(logger, "definition_without_handler", logging.WARNING, job_type=job_type)

    # Engine/sessionmaker are lazy: no connection is opened here.
    if session_factory is None:
        session_factory = get_sessionmaker()
        if dispose is None:
            dispose = get_engine().dispose

    stop_event = stop if stop is not None else threading.Event()
    restore = install_signal_handlers(stop_event) if install_signals else None
    try:
        Worker(
            session_factory,
            registry,
            WorkerConfig.from_settings(settings),
            dispose=dispose,
        ).run_forever(stop_event)
    finally:
        if restore is not None:
            restore()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
