"""Worker execution loop: claim, dispatch, persist result, recover, back off.

Semantics (see also README "Worker" once documented in the Compose commit):

- **At-least-once.** A job may run more than once (crash, lease expiry, lost
  acknowledgement). Handlers must be idempotent. The 300 s visibility timeout
  from :mod:`app.services.jobs.queue` is unchanged and there is NO heartbeat: a
  handler running longer than that may be re-run by ANOTHER worker's recovery;
  this worker's late result then returns ``False`` (``OWNERSHIP_LOST``) and is
  never written over the newer owner.
- **Session lifecycle.** Every queue operation uses its own short session that
  is closed before the handler runs and reopened for result persistence, so no
  transaction or pooled connection is held while a handler executes.
- **Recovery** (``recover_stale``) runs between jobs on a monotonic cadence in
  the same thread, never concurrently with a handler.
- **Handler failures vs infrastructure failures.** ``JobExecutionError`` and
  other ordinary exceptions are recorded through ``JobQueue.fail`` with
  controlled codes. Any ``SQLAlchemyError`` raised inside a handler is treated as
  an infrastructure failure: nothing is written to the job (it is never recorded
  as ``UNHANDLED_EXCEPTION``), the job stays ``running`` and is requeued by lease
  expiry (``LEASE_EXPIRED``) after the visibility timeout, bounded by
  ``max_attempts``. The loop backs off with bounded exponential delays.
- **Result persistence** is attempted up to three times with bounded backoff;
  the handler is never re-run. If an attempt raised an infrastructure error and a
  later attempt reports ownership lost, the first commit may have succeeded
  (ambiguous commit) or ownership was truly lost; both are logged as
  ``ambiguous_or_lost``.
- **Engine disposal** happens only after repeated (multiple of the threshold)
  consecutive connection-level failures; ``pool_pre_ping`` handles isolated drops.
- **Unknown handlers** go through the normal retry policy (``UNKNOWN_JOB_TYPE``);
  during mixed-version rolling deployments this may consume retry attempts.
- **Shutdown.** Stop is checked before claiming only. A claimed job is always
  executed and its result persisted before exit. A second signal terminates the
  process immediately and leaves the job ``running`` until recovery.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from sqlalchemy.exc import (
    DBAPIError,
    DisconnectionError,
    InterfaceError,
    OperationalError,
    SQLAlchemyError,
)
from sqlalchemy.orm import Session

from app.config import Settings
from app.services.jobs.errors import JobExecutionError, error_code_for
from app.services.jobs.queue import ClaimedJob, JobQueue
from app.worker.events import log_event
from app.worker.handlers import HandlerRegistry

LOGGER: Final = logging.getLogger("app.worker")

UNKNOWN_JOB_TYPE_CODE: Final = "UNKNOWN_JOB_TYPE"
RESULT_PERSIST_ATTEMPTS: Final = 3
DISPOSE_THRESHOLD: Final = 5


class Outcome(StrEnum):
    IDLE = "idle"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN_HANDLER = "unknown_handler"
    OWNERSHIP_LOST = "ownership_lost"
    RESULT_NOT_RECORDED = "result_not_recorded"


@dataclass(frozen=True)
class WorkerConfig:
    worker_id: str
    poll_interval: float
    recovery_interval: float
    backoff_base: float
    backoff_cap: float
    dispose_threshold: int = DISPOSE_THRESHOLD

    @classmethod
    def from_settings(cls, settings: Settings) -> WorkerConfig:
        return cls(
            worker_id=settings.worker_id,
            poll_interval=settings.worker_poll_interval_seconds,
            recovery_interval=settings.worker_recovery_interval_seconds,
            backoff_base=settings.worker_db_backoff_base_seconds,
            backoff_cap=settings.worker_db_backoff_cap_seconds,
        )


def is_infra_error(exc: BaseException) -> bool:
    """Database/infrastructure failure (as opposed to an ordinary handler error)."""
    return isinstance(exc, SQLAlchemyError)


def is_connection_level(exc: BaseException | None) -> bool:
    """Failure that suggests a broken connection pool (never schema/SQL errors)."""
    if exc is None:
        return False
    if isinstance(exc, OperationalError | InterfaceError | DisconnectionError):
        return True
    return isinstance(exc, DBAPIError) and exc.connection_invalidated


def infra_delay(failures: int, base: float, cap: float) -> float:
    """Bounded exponential backoff: ``min(base * 2**(failures-1), cap)``."""
    return float(min(base * 2 ** (max(failures, 1) - 1), cap))


class _Persist(StrEnum):
    OK = "ok"
    LOST = "lost"
    NOT_RECORDED = "not_recorded"


class Worker:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        registry: HandlerRegistry,
        config: WorkerConfig,
        *,
        dispose: Callable[[], None] | None = None,
        persist_sleep: Callable[[float], None] = time.sleep,
        logger: logging.Logger = LOGGER,
    ) -> None:
        self._session_factory = session_factory
        self._registry = registry
        self._config = config
        self._dispose = dispose
        self._persist_sleep = persist_sleep
        self._logger = logger
        self._last_infra_exc: BaseException | None = None

    # --- logging helper ------------------------------------------------------
    def _log(self, event: str, level: int = logging.INFO, **fields: object) -> None:
        log_event(self._logger, event, level, worker_id=self._config.worker_id, **fields)

    # --- single iteration ----------------------------------------------------
    def run_once(self) -> Outcome:
        """Claim and process at most one job. Infra errors on claim propagate."""
        with self._session_factory() as session:
            claimed = JobQueue(session).claim(self._config.worker_id)
        if claimed is None:
            return Outcome.IDLE

        self._log(
            "job_claimed", job_id=claimed.id, job_type=claimed.job_type, attempt=claimed.attempts
        )
        handler = self._registry.get(claimed.job_type)
        if handler is None:
            self._log(
                "job_unknown_type",
                logging.WARNING,
                job_id=claimed.id,
                job_type=claimed.job_type,
                attempt=claimed.attempts,
            )
            result = self._persist(
                claimed,
                lambda q: q.fail(claimed.id, claimed.claim_token, error_code=UNKNOWN_JOB_TYPE_CODE),
            )
            return self._outcome(result, Outcome.UNKNOWN_HANDLER)

        started = time.monotonic()
        try:
            handler(claimed)
        except JobExecutionError as exc:
            code, detail = error_code_for(exc)
            result = self._persist(
                claimed,
                lambda q: q.fail(claimed.id, claimed.claim_token, error_code=code, detail=detail),
            )
            self._log(
                "job_failed",
                logging.WARNING,
                job_id=claimed.id,
                job_type=claimed.job_type,
                attempt=claimed.attempts,
                error_code=code,
                duration_ms=(time.monotonic() - started) * 1000,
            )
            return self._outcome(result, Outcome.FAILED)
        except Exception as exc:
            if is_infra_error(exc):
                self._last_infra_exc = exc
                self._log(
                    "db_error",
                    logging.ERROR,
                    job_id=claimed.id,
                    job_type=claimed.job_type,
                    exc_class=type(exc).__name__,
                )
                return Outcome.RESULT_NOT_RECORDED
            code, detail = error_code_for(exc)
            result = self._persist(
                claimed,
                lambda q: q.fail(claimed.id, claimed.claim_token, error_code=code, detail=detail),
            )
            self._log(
                "job_failed",
                logging.WARNING,
                job_id=claimed.id,
                job_type=claimed.job_type,
                attempt=claimed.attempts,
                error_code=code,
                exc_class=type(exc).__name__,
                duration_ms=(time.monotonic() - started) * 1000,
            )
            return self._outcome(result, Outcome.FAILED)

        duration_ms = (time.monotonic() - started) * 1000
        result = self._persist(claimed, lambda q: q.complete(claimed.id, claimed.claim_token))
        if result is _Persist.OK:
            self._log(
                "job_succeeded",
                job_id=claimed.id,
                job_type=claimed.job_type,
                attempt=claimed.attempts,
                duration_ms=duration_ms,
            )
        return self._outcome(result, Outcome.SUCCEEDED)

    @staticmethod
    def _outcome(result: _Persist, ok: Outcome) -> Outcome:
        if result is _Persist.OK:
            return ok
        if result is _Persist.LOST:
            return Outcome.OWNERSHIP_LOST
        return Outcome.RESULT_NOT_RECORDED

    def _persist(self, claimed: ClaimedJob, op: Callable[[JobQueue], bool]) -> _Persist:
        """Persist a result with bounded retries; never re-runs the handler."""
        infra_seen = False
        for attempt in range(1, RESULT_PERSIST_ATTEMPTS + 1):
            try:
                with self._session_factory() as session:
                    applied = op(JobQueue(session))
            except SQLAlchemyError as exc:
                infra_seen = True
                self._last_infra_exc = exc
                self._log(
                    "db_error",
                    logging.ERROR,
                    job_id=claimed.id,
                    attempt=attempt,
                    exc_class=type(exc).__name__,
                )
                if attempt < RESULT_PERSIST_ATTEMPTS:
                    self._persist_sleep(
                        infra_delay(attempt, self._config.backoff_base, self._config.backoff_cap)
                    )
                continue
            if applied:
                return _Persist.OK
            if infra_seen:
                self._log(
                    "job_ownership_lost",
                    job_id=claimed.id,
                    job_type=claimed.job_type,
                    outcome="ambiguous_or_lost",
                )
            else:
                self._log(
                    "job_ownership_lost",
                    logging.WARNING,
                    job_id=claimed.id,
                    job_type=claimed.job_type,
                    outcome="ownership_lost",
                )
            return _Persist.LOST
        self._log(
            "result_not_recorded",
            logging.ERROR,
            job_id=claimed.id,
            job_type=claimed.job_type,
        )
        return _Persist.NOT_RECORDED

    # --- recovery ------------------------------------------------------------
    def recover_stale(self) -> int:
        with self._session_factory() as session:
            recovered = JobQueue(session).recover_stale()
        if recovered > 0:
            self._log("stale_recovered", recovered=recovered)
        return recovered

    # --- loop ----------------------------------------------------------------
    def run_forever(
        self,
        stop: threading.Event,
        *,
        wait: Callable[[float], bool] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        wait_fn = wait if wait is not None else stop.wait
        cfg = self._config
        self._log("worker_started")
        if not self._registry.job_types():
            self._log("no_handlers_registered", logging.WARNING)

        next_recovery = monotonic()
        failures = 0
        while not stop.is_set():
            failed_exc: BaseException | None = None
            outcome: Outcome | None = None
            try:
                if monotonic() >= next_recovery:
                    self.recover_stale()
                    next_recovery = monotonic() + cfg.recovery_interval
                if stop.is_set():
                    break
                outcome = self.run_once()
            except SQLAlchemyError as exc:
                failed_exc = exc
            else:
                if outcome is Outcome.RESULT_NOT_RECORDED:
                    failed_exc = self._last_infra_exc

            if outcome is Outcome.RESULT_NOT_RECORDED or failed_exc is not None:
                failures += 1
                delay = infra_delay(failures, cfg.backoff_base, cfg.backoff_cap)
                self._log(
                    "db_error",
                    logging.ERROR,
                    exc_class=type(failed_exc).__name__ if failed_exc else None,
                    delay_s=delay,
                )
                self._maybe_dispose(failures, failed_exc)
                wait_fn(delay)
                continue

            failures = 0
            if outcome is Outcome.IDLE:
                wait_fn(cfg.poll_interval)

        self._log("worker_stopping")
        self._log("worker_stopped")

    def _maybe_dispose(self, failures: int, exc: BaseException | None) -> None:
        threshold = self._config.dispose_threshold
        if (
            self._dispose is not None
            and failures >= threshold
            and failures % threshold == 0
            and is_connection_level(exc)
        ):
            self._dispose()
