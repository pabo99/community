"""Structured, secret-safe ``key=value`` scheduler logging.

Mirrors ``app.worker.events`` (value encoding is reused from there; the import
direction is scheduler -> worker.events only) with the scheduler's own field
allow-list. Payloads, dedup-key construction beyond ``schedule_id`` + ``slot``,
exception messages, tracebacks, URLs and tokens are never logged: only
allow-listed fields are emitted, others are dropped. Logging never raises.
"""

from __future__ import annotations

import logging
from typing import Final

from app.services.jobs.errors import format_last_error
from app.worker.events import encode_value

ALLOWED_FIELDS: Final[tuple[str, ...]] = (
    "schedule_id",
    "job_type",
    "slot",
    "job_id",
    "outcome",
    "error_code",
    "exc_class",
    "delay_s",
    "attempt",
    "attempts",
    "lateness_s",
    "interval_s",
    "count",
)

EVENTS: Final[frozenset[str]] = frozenset(
    {
        "schedule_registered",
        "scheduler_started",
        "scheduler_stopping",
        "scheduler_stopped",
        "scheduler_shutdown_timeout",
        "scheduler_startup_failed",
        "job_missed_by_scheduler",
        "job_skipped_max_instances",
        "job_callback_error",
        "no_schedules_enabled",
        "job_enqueued",
        "job_duplicate_skipped",
        "enqueue_missed",
        "enqueue_db_error",
        "enqueue_gave_up",
        "enqueue_stopped",
        "enqueue_rejected",
        "enqueue_error",
    }
)


def log_event(
    logger: logging.Logger, event: str, level: int = logging.INFO, /, **fields: object
) -> None:
    """Emit ``event=<name> k=v ...`` with allow-listed, encoded fields only."""
    try:
        name = event if event in EVENTS else "invalid_event"
        parts = [f"event={name}"]
        for key in ALLOWED_FIELDS:
            value = fields.get(key)
            if value is None:
                continue
            if key == "error_code":
                value = format_last_error(str(value))
            parts.append(f"{key}={encode_value(value)}")
        logger.log(level, " ".join(parts))
    except Exception:  # logging must never break the scheduler
        return
