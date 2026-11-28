"""End-to-end demo job lifecycle against the isolated TEST database.

Uses the real production handler registry and the real worker. No sleeping:
retry eligibility is forced with ``UPDATE jobs SET run_at`` on the TEST
database only, and ``persist_sleep`` is injected.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

import pytest
from app.cli import enqueue_demo
from app.jobs.definitions import register_job_definitions
from app.jobs.demo import (
    DEMO_JOB_TYPE,
    DEMO_PERSISTENT_FAILURE,
    DEMO_TRANSIENT_FAILURE,
)
from app.models.job import (
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_RETRYING,
    STATUS_SUCCEEDED,
    Job,
)
from app.services.jobs.backoff import backoff
from app.services.jobs.errors import JobExecutionError
from app.services.jobs.queue import ClaimedJob, JobQueue
from app.worker.demo_handler import handle_demo
from app.worker.handlers import build_handler_registry
from app.worker.runner import Outcome, Worker, WorkerConfig
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def lifecycle_engine(test_database_url: str, migrated_engine: Engine) -> Iterator[Engine]:
    engine = create_engine(test_database_url, pool_pre_ping=True, future=True)
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def _clean(lifecycle_engine: Engine) -> Iterator[None]:
    def wipe() -> None:
        with lifecycle_engine.begin() as conn:
            conn.execute(text("DELETE FROM jobs"))

    register_job_definitions()
    wipe()
    yield
    wipe()


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def worker(lifecycle_engine: Engine, sleeps: list[float]) -> Worker:
    factory = sessionmaker(bind=lifecycle_engine, expire_on_commit=False)
    config = WorkerConfig(
        worker_id="demo-test-worker",
        poll_interval=2.0,
        recovery_interval=60.0,
        backoff_base=1.0,
        backoff_cap=30.0,
    )
    return Worker(factory, build_handler_registry(), config, persist_sleep=sleeps.append)


def _enqueue(engine: Engine, payload: dict[str, object], max_attempts: int) -> uuid.UUID:
    with Session(engine, expire_on_commit=False) as s:
        return JobQueue(s).enqueue(DEMO_JOB_TYPE, payload, max_attempts=max_attempts).id


def _row(engine: Engine, job_id: uuid.UUID) -> Job:
    with Session(engine, expire_on_commit=False) as s:
        job = s.get(Job, job_id)
        assert job is not None
        return job


def _make_eligible(engine: Engine, job_id: uuid.UUID) -> None:
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET run_at = now() WHERE id = :i"), {"i": job_id})


def _assert_released(row: Job) -> None:
    assert row.locked_at is None
    assert row.locked_by is None
    assert row.claim_token is None


def _assert_window(row: Job, before: datetime, after: datetime, attempt: int) -> None:
    delay = backoff(attempt)
    assert before + delay <= row.run_at <= after + delay


def test_success(lifecycle_engine: Engine, worker: Worker) -> None:
    job_id = _enqueue(lifecycle_engine, {"scenario": "success"}, 1)
    assert _row(lifecycle_engine, job_id).status == STATUS_PENDING
    assert worker.run_once() is Outcome.SUCCEEDED
    row = _row(lifecycle_engine, job_id)
    assert row.status == STATUS_SUCCEEDED
    assert row.attempts == 1
    assert row.started_at is not None
    assert row.finished_at is not None
    assert row.finished_at >= row.started_at
    assert row.last_error is None
    _assert_released(row)
    assert worker.run_once() is Outcome.IDLE


def test_flaky_retries_then_succeeds(lifecycle_engine: Engine, worker: Worker) -> None:
    job_id = _enqueue(lifecycle_engine, {"scenario": "flaky", "succeed_on_attempt": 2}, 3)
    before = datetime.now(UTC)
    assert worker.run_once() is Outcome.FAILED
    after = datetime.now(UTC)
    row = _row(lifecycle_engine, job_id)
    assert row.status == STATUS_RETRYING
    assert row.attempts == 1
    assert row.last_error == f"{DEMO_TRANSIENT_FAILURE}: attempt below threshold"
    assert row.started_at is not None
    assert row.finished_at is None
    _assert_released(row)
    _assert_window(row, before, after, 1)
    # Not eligible yet: backoff has not elapsed.
    assert worker.run_once() is Outcome.IDLE
    _make_eligible(lifecycle_engine, job_id)
    assert worker.run_once() is Outcome.SUCCEEDED
    row = _row(lifecycle_engine, job_id)
    assert row.status == STATUS_SUCCEEDED
    assert row.attempts == 2
    assert row.finished_at is not None
    assert row.last_error is None
    _assert_released(row)


def test_always_fail_exhausts_attempts(
    lifecycle_engine: Engine, worker: Worker, caplog: pytest.LogCaptureFixture
) -> None:
    job_id = _enqueue(lifecycle_engine, {"scenario": "always_fail"}, 3)
    expected = f"{DEMO_PERSISTENT_FAILURE}: scenario always fails"
    with caplog.at_level(logging.INFO, logger="app.worker"):
        for attempt in (1, 2):
            before = datetime.now(UTC)
            assert worker.run_once() is Outcome.FAILED
            after = datetime.now(UTC)
            row = _row(lifecycle_engine, job_id)
            assert row.status == STATUS_RETRYING
            assert row.attempts == attempt
            assert row.last_error == expected
            assert row.finished_at is None
            _assert_released(row)
            _assert_window(row, before, after, attempt)
            assert worker.run_once() is Outcome.IDLE
            _make_eligible(lifecycle_engine, job_id)
        assert worker.run_once() is Outcome.FAILED
    row = _row(lifecycle_engine, job_id)
    assert row.status == STATUS_FAILED
    assert row.attempts == 3
    assert row.last_error == expected
    assert row.started_at is not None
    assert row.finished_at is not None
    _assert_released(row)
    assert worker.run_once() is Outcome.IDLE
    assert caplog.text.count("event=job_failed") == 3
    assert f"error_code={DEMO_PERSISTENT_FAILURE}" in caplog.text
    assert "claim_token" not in caplog.text
    assert "scenario" not in caplog.text


def test_handler_is_idempotent_and_writes_nothing(lifecycle_engine: Engine) -> None:
    job_id = _enqueue(lifecycle_engine, {"scenario": "flaky", "succeed_on_attempt": 2}, 3)
    before = _row(lifecycle_engine, job_id)
    claimed = ClaimedJob(
        id=job_id,
        job_type=DEMO_JOB_TYPE,
        payload={"scenario": "flaky", "succeed_on_attempt": 2},
        attempts=2,
        max_attempts=3,
        claim_token=uuid.uuid4(),
    )
    handle_demo(claimed)
    handle_demo(claimed)
    flaky_first = ClaimedJob(**{**claimed.__dict__, "attempts": 1})
    for _ in range(2):
        with pytest.raises(JobExecutionError) as info:
            handle_demo(flaky_first)
        assert info.value.code == DEMO_TRANSIENT_FAILURE
    after = _row(lifecycle_engine, job_id)
    assert (after.status, after.attempts, after.run_at, after.last_error) == (
        before.status,
        before.attempts,
        before.run_at,
        before.last_error,
    )


def test_cli_enqueues_into_test_database(
    lifecycle_engine: Engine, capsys: pytest.CaptureFixture[str]
) -> None:
    factory: Callable[[], Session] = sessionmaker(bind=lifecycle_engine, expire_on_commit=False)
    code = enqueue_demo.main(
        ["--scenario", "flaky", "--max-attempts", "4", "--succeed-on-attempt", "3"],
        session_factory=factory,
    )
    assert code == 0
    out = capsys.readouterr().out.strip()
    job_id = uuid.UUID(out.split()[0].removeprefix("job_id="))
    row = _row(lifecycle_engine, job_id)
    assert row.status == STATUS_PENDING
    assert row.job_type == DEMO_JOB_TYPE
    assert row.max_attempts == 4
    assert row.payload == {"scenario": "flaky", "succeed_on_attempt": 3}
    assert row.run_at <= datetime.now(UTC) + timedelta(seconds=1)
