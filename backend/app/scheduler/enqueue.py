"""Enqueue-on-fire: turn one scheduler callback into at most one queued job.

The scheduler is a producer only. :func:`fire` calls
``JobQueue.enqueue_once`` with the dedup key ``<schedule_id>:<slot>``; the
database unique constraint (M1-12a) is what prevents duplicates, including
across several scheduler processes.

Slot identity
    The clock is read ONCE at callback entry. The slot and dedup key are
    computed once from that reading and reused unchanged on every retry, even
    when retries run after the next interval boundary.

Associating a delayed callback with its slot (APScheduler 3.x limitations)
    APScheduler 3.x does not pass the scheduled run time to a plain callable,
    so the slot is inferred from the clock at entry. This is sound because
    (1) APScheduler checks ``misfire_grace_time`` when the executor starts the
    job and drops runs that are later than the grace (the callable is not
    invoked), and (2) schedules require ``grace < interval``, so an accepted
    callback started within grace of its intended grid point still floors to
    its own slot. As a defensive guard, if ``now - slot_start`` exceeds the
    grace the callback is treated as late/ambiguous: nothing is enqueued and
    ``MISSED`` is returned. Consequences:

    * Clock skew between the scheduler's clock and the callback's clock is
      only tolerated up to the grace; beyond that the run is MISSED.
    * Coalesced or delayed runs collapse into one callback, attributed to the
      CURRENT slot only.
    * Missed slots are never recovered (no catch-up).
    * Behavior is per process. Duplicates across instances are prevented by
      the DB dedup key, not by APScheduler.
    * Deduplication holds only while the row carrying the key is retained.

Retries
    Only infrastructure errors (``SQLAlchemyError``) are retried: at most
    ``max_attempts`` attempts, exponential delay ``min(base * 2**n, cap)``,
    waiting through an interruptible ``wait`` (``stop.wait`` by default). The
    first attempt always runs. Retrying is safe because ``enqueue_once`` is
    idempotent per key. :func:`fire` never raises.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.scheduler.events import log_event
from app.scheduler.schedules import ScheduleDefinition
from app.scheduler.slots import dedup_key_for, format_slot, lateness, slot_for
from app.services.jobs.errors import JobError
from app.services.jobs.queue import JobQueue

logger = logging.getLogger("app.scheduler.enqueue")


class FireOutcome(StrEnum):
    ENQUEUED = "enqueued"
    DUPLICATE = "duplicate"
    MISSED = "missed"
    EXHAUSTED = "exhausted"
    STOPPED = "stopped"
    REJECTED = "rejected"
    ERROR = "error"


def utcnow() -> datetime:
    return datetime.now(UTC)


def fire(
    definition: ScheduleDefinition,
    *,
    session_factory: Callable[[], Session],
    stop: threading.Event,
    now_fn: Callable[[], datetime] = utcnow,
    wait: Callable[[float], bool] | None = None,
    base_delay_s: float,
    cap_delay_s: float,
    max_attempts: int,
) -> FireOutcome:
    """Enqueue the job for the slot containing the current time. Never raises."""
    try:
        return _fire(
            definition,
            session_factory=session_factory,
            stop=stop,
            now_fn=now_fn,
            wait=wait if wait is not None else stop.wait,
            base_delay_s=base_delay_s,
            cap_delay_s=cap_delay_s,
            max_attempts=max_attempts,
        )
    except Exception as exc:  # fire must never raise into APScheduler
        log_event(
            logger,
            "enqueue_error",
            logging.ERROR,
            schedule_id=definition.id,
            job_type=definition.job_type,
            outcome=FireOutcome.ERROR,
            exc_class=type(exc).__name__,
        )
        return FireOutcome.ERROR


def _fire(
    definition: ScheduleDefinition,
    *,
    session_factory: Callable[[], Session],
    stop: threading.Event,
    now_fn: Callable[[], datetime],
    wait: Callable[[float], bool],
    base_delay_s: float,
    cap_delay_s: float,
    max_attempts: int,
) -> FireOutcome:
    now = now_fn()  # the only clock read: slot and key never change afterwards
    slot = slot_for(definition.interval_seconds, now)
    slot_text = format_slot(slot)
    key = dedup_key_for(definition.id, slot)
    base = {"schedule_id": definition.id, "job_type": definition.job_type, "slot": slot_text}

    late = lateness(slot, now)
    if late.total_seconds() > definition.misfire_grace_seconds:
        log_event(
            logger,
            "enqueue_missed",
            logging.WARNING,
            **base,
            outcome=FireOutcome.MISSED,
            lateness_s=late.total_seconds(),
        )
        return FireOutcome.MISSED

    attempt = 0
    while True:
        attempt += 1
        try:
            with session_factory() as session:
                result = JobQueue(session).enqueue_once(
                    definition.job_type,
                    dict(definition.payload),
                    dedup_key=key,
                    max_attempts=definition.max_attempts,
                )
        except SQLAlchemyError as exc:
            delay = min(base_delay_s * 2 ** (attempt - 1), cap_delay_s)
            log_event(
                logger,
                "enqueue_db_error",
                logging.WARNING,
                **base,
                attempt=attempt,
                delay_s=delay,
                exc_class=type(exc).__name__,
            )
            if attempt >= max_attempts:
                log_event(
                    logger,
                    "enqueue_gave_up",
                    logging.ERROR,
                    **base,
                    outcome=FireOutcome.EXHAUSTED,
                    attempts=attempt,
                )
                return FireOutcome.EXHAUSTED
            if stop.is_set() or wait(delay):
                log_event(
                    logger,
                    "enqueue_stopped",
                    logging.WARNING,
                    **base,
                    outcome=FireOutcome.STOPPED,
                    attempts=attempt,
                )
                return FireOutcome.STOPPED
            continue
        except (JobError, ValueError) as exc:
            log_event(
                logger,
                "enqueue_rejected",
                logging.ERROR,
                **base,
                outcome=FireOutcome.REJECTED,
                exc_class=type(exc).__name__,
            )
            return FireOutcome.REJECTED

        if result.created:
            log_event(
                logger,
                "job_enqueued",
                **base,
                outcome=FireOutcome.ENQUEUED,
                job_id=result.job_id,
            )
            return FireOutcome.ENQUEUED
        log_event(
            logger,
            "job_duplicate_skipped",
            **base,
            outcome=FireOutcome.DUPLICATE,
            job_id=result.job_id,
        )
        return FireOutcome.DUPLICATE
