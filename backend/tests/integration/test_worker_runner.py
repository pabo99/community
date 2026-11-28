"""Integration tests for the worker runner against the isolated TEST database.

Uses a dedicated engine so pooled-connection accounting is exact, and a Session
subclass that injects deterministic commit failures during result persistence.
Rows are deleted from the TEST database only (guarded by ``test_database_url``).
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import pytest
from app.models.job import (
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_RETRYING,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    Job,
)
from app.services.jobs import payloads
from app.services.jobs.errors import JobExecutionError
from app.services.jobs.queue import ClaimedJob, JobQueue
from app.worker.handlers import (
    HandlerRegistrationError,
    HandlerRegistry,
    JobHandler,
    validate_registry,
)
from app.worker.runner import Outcome, Worker, WorkerConfig
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

pytestmark = pytest.mark.integration

_EMPTY_DB_NAME = "community_worker_empty_check"
_SECRET = "s3cr3t-handler-password"


class ScriptedSession(Session):
    """Session whose ``commit`` follows a class-level script.

    ``ok`` commits; ``fail_before`` rolls back then raises; ``fail_after``
    commits for real then raises (lost acknowledgement).
    """

    script: list[str] = []  # noqa: RUF012

    def commit(self) -> None:
        action = ScriptedSession.script.pop(0) if ScriptedSession.script else "ok"
        if action == "ok":
            super().commit()
            return
        if action == "fail_before":
            self.rollback()
        else:
            super().commit()
        raise OperationalError("COMMIT", {}, Exception("scripted"))


@pytest.fixture(scope="module")
def worker_engine(test_database_url: str, migrated_engine: Engine) -> Iterator[Engine]:
    engine = create_engine(test_database_url, pool_pre_ping=True, future=True)
    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(worker_engine: Engine) -> sessionmaker[ScriptedSession]:
    return sessionmaker(bind=worker_engine, class_=ScriptedSession, expire_on_commit=False)


@pytest.fixture(autouse=True)
def _clean(worker_engine: Engine) -> Iterator[None]:
    ScriptedSession.script = []

    def wipe() -> None:
        with worker_engine.begin() as conn:
            conn.execute(text("DELETE FROM jobs"))

    wipe()
    yield
    ScriptedSession.script = []
    wipe()


@pytest.fixture
def job_type() -> str:
    name = f"test.worker.{uuid.uuid4().hex[:8]}"
    payloads.register_job_type(name)
    return name


@pytest.fixture
def sleeps() -> list[float]:
    return []


def _config(**kwargs: object) -> WorkerConfig:
    base = {
        "worker_id": "test-worker",
        "poll_interval": 2.0,
        "recovery_interval": 60.0,
        "backoff_base": 1.0,
        "backoff_cap": 30.0,
    }
    base.update(kwargs)
    return WorkerConfig(**base)  # type: ignore[arg-type]


@pytest.fixture
def make_worker(
    session_factory: sessionmaker[ScriptedSession], sleeps: list[float]
) -> Callable[..., Worker]:
    def build(handlers: dict[str, JobHandler], **cfg: object) -> Worker:
        registry = HandlerRegistry()
        for name, handler in handlers.items():
            registry.register(name, handler)
        return Worker(session_factory, registry, _config(**cfg), persist_sleep=sleeps.append)

    return build


def _enqueue(engine: Engine, job_type: str, max_attempts: int = 3) -> uuid.UUID:
    with Session(engine, expire_on_commit=False) as s:
        return JobQueue(s).enqueue(job_type, {}, max_attempts=max_attempts).id


def _row(engine: Engine, job_id: uuid.UUID) -> Job:
    with Session(engine, expire_on_commit=False) as s:
        job = s.get(Job, job_id)
        assert job is not None
        return job


def _noop(_job: ClaimedJob) -> None:
    return None


def test_success(worker_engine: Engine, make_worker: Callable[..., Worker], job_type: str) -> None:
    job_id = _enqueue(worker_engine, job_type)
    assert make_worker({job_type: _noop}).run_once() is Outcome.SUCCEEDED
    row = _row(worker_engine, job_id)
    assert row.status == STATUS_SUCCEEDED
    assert row.finished_at is not None
    assert row.last_error is None


def test_idle(make_worker: Callable[..., Worker]) -> None:
    assert make_worker({}).run_once() is Outcome.IDLE


def test_job_execution_error_retries_then_fails(
    worker_engine: Engine, make_worker: Callable[..., Worker], job_type: str
) -> None:
    def handler(_job: ClaimedJob) -> None:
        raise JobExecutionError("BAD_INPUT", "nope")

    job_id = _enqueue(worker_engine, job_type, max_attempts=3)
    worker = make_worker({job_type: handler})
    assert worker.run_once() is Outcome.FAILED
    row = _row(worker_engine, job_id)
    assert row.status == STATUS_RETRYING
    assert row.last_error == "BAD_INPUT: nope"

    terminal = _enqueue(worker_engine, job_type, max_attempts=1)
    with worker_engine.begin() as conn:
        conn.execute(
            text("UPDATE jobs SET run_at = now() + interval '1 day' WHERE id = :i"), {"i": job_id}
        )
    assert worker.run_once() is Outcome.FAILED
    assert _row(worker_engine, terminal).status == STATUS_FAILED


def test_secret_in_exception_never_persisted_or_logged(
    worker_engine: Engine,
    make_worker: Callable[..., Worker],
    job_type: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(_job: ClaimedJob) -> None:
        raise RuntimeError(_SECRET)

    job_id = _enqueue(worker_engine, job_type)
    with caplog.at_level(logging.DEBUG):
        assert make_worker({job_type: handler}).run_once() is Outcome.FAILED
    row = _row(worker_engine, job_id)
    assert row.last_error == "UNHANDLED_EXCEPTION"
    assert _SECRET not in caplog.text
    assert "exc_class=RuntimeError" in caplog.text


def test_unknown_handler_uses_retry_policy(
    worker_engine: Engine, make_worker: Callable[..., Worker], job_type: str
) -> None:
    job_id = _enqueue(worker_engine, job_type, max_attempts=2)
    worker = make_worker({})
    assert worker.run_once() is Outcome.UNKNOWN_HANDLER
    row = _row(worker_engine, job_id)
    assert row.status == STATUS_RETRYING
    assert row.last_error == "UNKNOWN_JOB_TYPE"
    with worker_engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET run_at = now() WHERE id = :i"), {"i": job_id})
    assert worker.run_once() is Outcome.UNKNOWN_HANDLER
    assert _row(worker_engine, job_id).status == STATUS_FAILED


def test_ownership_loss_does_not_overwrite_new_owner(
    worker_engine: Engine, make_worker: Callable[..., Worker], job_type: str
) -> None:
    other: dict[str, uuid.UUID] = {}

    def handler(_job: ClaimedJob) -> None:
        future = datetime.now(UTC) + timedelta(hours=1)
        with Session(worker_engine, expire_on_commit=False) as s:
            assert JobQueue(s).recover_stale(now=future) == 1
        with Session(worker_engine, expire_on_commit=False) as s:
            claimed = JobQueue(s).claim("other-worker", now=future)
        assert claimed is not None
        other["token"] = claimed.claim_token

    job_id = _enqueue(worker_engine, job_type)
    assert make_worker({job_type: handler}).run_once() is Outcome.OWNERSHIP_LOST
    row = _row(worker_engine, job_id)
    assert row.status == STATUS_RUNNING
    assert row.claim_token == other["token"]
    assert row.locked_by == "other-worker"


def test_no_connection_held_during_handler(
    worker_engine: Engine, make_worker: Callable[..., Worker], job_type: str
) -> None:
    seen: list[int] = []

    def handler(_job: ClaimedJob) -> None:
        seen.append(worker_engine.pool.checkedout())  # type: ignore[attr-defined]

    _enqueue(worker_engine, job_type)
    assert make_worker({job_type: handler}).run_once() is Outcome.SUCCEEDED
    assert seen == [0]


def test_failure_does_not_stop_drain(
    worker_engine: Engine, make_worker: Callable[..., Worker], job_type: str
) -> None:
    stop = threading.Event()
    calls: list[int] = []

    def handler(_job: ClaimedJob) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise JobExecutionError("FIRST")
        stop.set()

    first = _enqueue(worker_engine, job_type, max_attempts=1)
    second = _enqueue(worker_engine, job_type, max_attempts=1)
    make_worker({job_type: handler}).run_forever(stop, wait=lambda _d: stop.is_set())
    statuses = {_row(worker_engine, first).status, _row(worker_engine, second).status}
    assert statuses == {STATUS_FAILED, STATUS_SUCCEEDED}


@pytest.mark.parametrize(
    "make_exc",
    [
        lambda: OperationalError("select 1", {}, Exception(_SECRET)),
        lambda: IntegrityError("insert", {}, Exception(_SECRET)),
    ],
)
def test_infra_exception_in_handler_is_not_recorded(
    worker_engine: Engine,
    make_worker: Callable[..., Worker],
    job_type: str,
    caplog: pytest.LogCaptureFixture,
    make_exc: Callable[[], Exception],
) -> None:
    def handler(_job: ClaimedJob) -> None:
        raise make_exc()

    job_id = _enqueue(worker_engine, job_type)
    with caplog.at_level(logging.DEBUG):
        assert make_worker({job_type: handler}).run_once() is Outcome.RESULT_NOT_RECORDED
    row = _row(worker_engine, job_id)
    assert row.status == STATUS_RUNNING
    assert row.last_error is None
    assert "event=db_error" in caplog.text
    assert "exc_class=" in caplog.text
    assert _SECRET not in caplog.text

    with Session(worker_engine, expire_on_commit=False) as s:
        assert JobQueue(s).recover_stale(now=datetime.now(UTC) + timedelta(hours=1)) == 1
    row = _row(worker_engine, job_id)
    assert row.status == STATUS_RETRYING
    assert row.last_error == "LEASE_EXPIRED"


def _scripting_handler(script: list[str], calls: list[int]) -> JobHandler:
    def handler(_job: ClaimedJob) -> None:
        calls.append(1)
        ScriptedSession.script[:] = script

    return handler


@pytest.mark.parametrize(
    ("script", "expected"), [(["fail_before"], [1.0]), (["fail_before"] * 2, [1.0, 2.0])]
)
def test_result_write_retries_then_succeeds(
    worker_engine: Engine,
    make_worker: Callable[..., Worker],
    job_type: str,
    sleeps: list[float],
    script: list[str],
    expected: list[float],
) -> None:
    calls: list[int] = []
    job_id = _enqueue(worker_engine, job_type)
    outcome = make_worker({job_type: _scripting_handler(script, calls)}).run_once()
    assert outcome is Outcome.SUCCEEDED
    assert calls == [1]
    assert sleeps == expected
    assert _row(worker_engine, job_id).status == STATUS_SUCCEEDED


def test_result_write_exhausted_leaves_job_running_then_recovers(
    worker_engine: Engine,
    make_worker: Callable[..., Worker],
    job_type: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[int] = []
    job_id = _enqueue(worker_engine, job_type)
    handler = _scripting_handler(["fail_before"] * 3, calls)
    with caplog.at_level(logging.DEBUG):
        outcome = make_worker({job_type: handler}).run_once()
    assert outcome is Outcome.RESULT_NOT_RECORDED
    assert calls == [1]
    assert _row(worker_engine, job_id).status == STATUS_RUNNING
    assert "event=result_not_recorded" in caplog.text
    with Session(worker_engine, expire_on_commit=False) as s:
        assert JobQueue(s).recover_stale(now=datetime.now(UTC) + timedelta(hours=1)) == 1


def test_ambiguous_commit_is_reported_as_ownership_lost(
    worker_engine: Engine,
    make_worker: Callable[..., Worker],
    job_type: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[int] = []
    job_id = _enqueue(worker_engine, job_type)
    handler = _scripting_handler(["fail_after"], calls)
    with caplog.at_level(logging.DEBUG):
        outcome = make_worker({job_type: handler}).run_once()
    assert outcome is Outcome.OWNERSHIP_LOST
    assert calls == [1]
    assert _row(worker_engine, job_id).status == STATUS_SUCCEEDED
    assert "outcome=ambiguous_or_lost" in caplog.text


def test_periodic_recovery_requeues_expired_job_before_claiming(
    worker_engine: Engine, make_worker: Callable[..., Worker], job_type: str
) -> None:
    job_id = _enqueue(worker_engine, job_type)
    with Session(worker_engine, expire_on_commit=False) as s:
        assert JobQueue(s).claim("crashed-worker") is not None
    with worker_engine.begin() as conn:
        conn.execute(
            text("UPDATE jobs SET locked_at = now() - interval '1 hour' WHERE id = :i"),
            {"i": job_id},
        )
    stop = threading.Event()

    def handler(_job: ClaimedJob) -> None:
        stop.set()

    make_worker({job_type: handler}).run_forever(stop, wait=lambda _d: stop.is_set())
    row = _row(worker_engine, job_id)
    assert row.status == STATUS_SUCCEEDED
    assert row.attempts == 2


def test_graceful_shutdown_persists_result_without_new_claim(
    worker_engine: Engine, make_worker: Callable[..., Worker], job_type: str
) -> None:
    stop = threading.Event()

    def handler(_job: ClaimedJob) -> None:
        stop.set()

    ids = [_enqueue(worker_engine, job_type), _enqueue(worker_engine, job_type)]
    make_worker({job_type: handler}).run_forever(stop, wait=lambda _d: stop.is_set())
    statuses = sorted(_row(worker_engine, i).status for i in ids)
    assert statuses == sorted([STATUS_SUCCEEDED, STATUS_PENDING])


def test_missing_schema_backs_off_without_crashing(
    test_database_url: str,
    migrated_engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    parts = urlsplit(test_database_url)
    admin = create_engine(
        test_database_url.replace(parts.path, "/postgres"),
        isolation_level="AUTOCOMMIT",
        future=True,
    )
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{_EMPTY_DB_NAME}"'))
        conn.execute(text(f'CREATE DATABASE "{_EMPTY_DB_NAME}"'))
    empty_url = test_database_url.replace(parts.path, f"/{_EMPTY_DB_NAME}")
    engine = create_engine(empty_url, future=True, poolclass=NullPool)
    try:
        disposed: list[int] = []
        worker = Worker(
            sessionmaker(bind=engine, expire_on_commit=False),
            HandlerRegistry(),
            _config(),
            dispose=lambda: disposed.append(1),
        )
        stop = threading.Event()
        delays: list[float] = []

        def wait(delay: float) -> bool:
            delays.append(delay)
            if len(delays) >= 3:
                stop.set()
            return stop.is_set()

        with caplog.at_level(logging.DEBUG):
            worker.run_forever(stop, wait=wait)
        assert delays == [1.0, 2.0, 4.0]
        assert disposed == []
        assert "exc_class=ProgrammingError" in caplog.text
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{_EMPTY_DB_NAME}"'))
        admin.dispose()


def test_startup_validation_rejects_handler_without_definition() -> None:
    registry = HandlerRegistry()
    registry.register("test.worker.orphan", _noop)
    with pytest.raises(HandlerRegistrationError, match="test.worker.orphan"):
        validate_registry(registry)


def test_cli_main_with_preset_stop_leaves_jobs_untouched(
    session_factory: sessionmaker[ScriptedSession], job_type: str, worker_engine: Engine
) -> None:
    from app.cli import worker as cli

    _enqueue(worker_engine, job_type)
    stop = threading.Event()
    stop.set()
    assert cli.main(stop=stop, install_signals=False, session_factory=session_factory) == 0
    with worker_engine.connect() as conn:
        statuses = conn.execute(text("SELECT status FROM jobs")).scalars().all()
    assert statuses == [STATUS_PENDING]
