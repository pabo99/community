"""The scheduler runner's job callable against the isolated PostgreSQL test database.

Real ``BackgroundScheduler`` objects are built and the registered job function is
invoked directly with a fixed injected clock; no scheduler thread is started
and no wall-clock waiting happens. The scheduler is a producer only: the
enqueued job is executed by the existing worker.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from app.config import Settings
from app.jobs.definitions import register_job_definitions
from app.jobs.demo import DEMO_JOB_TYPE
from app.models.job import STATUS_SUCCEEDED, Job
from app.scheduler.enqueue import FireOutcome
from app.scheduler.runner import SchedulerRunner, build_scheduler
from app.scheduler.schedules import ScheduleDefinition
from app.worker.handlers import build_handler_registry
from app.worker.runner import Outcome, Worker, WorkerConfig
from sqlalchemy import Engine, create_engine, delete, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

pytestmark = pytest.mark.integration

_LOCK_TIMEOUT_MS = 10000
_STATEMENT_TIMEOUT_MS = 15000
_NOW = datetime(2026, 10, 4, 12, 0, 5, tzinfo=UTC)
_SLOT = "20261004T120000Z"


class ScriptedSession(Session):
    """``commit`` follows a class-level script (``ok`` or ``fail_before``)."""

    script: list[str] = []  # noqa: RUF012

    def commit(self) -> None:
        action = ScriptedSession.script.pop(0) if ScriptedSession.script else "ok"
        if action == "ok":
            super().commit()
            return
        self.rollback()
        raise OperationalError("COMMIT", {}, Exception("scripted"))


@pytest.fixture(scope="module")
def runner_engine(test_database_url: str, migrated_engine: Engine) -> Iterator[Engine]:
    engine = create_engine(
        test_database_url,
        pool_pre_ping=True,
        future=True,
        connect_args={
            "options": f"-c lock_timeout={_LOCK_TIMEOUT_MS} "
            f"-c statement_timeout={_STATEMENT_TIMEOUT_MS}"
        },
    )
    yield engine
    engine.dispose()


@pytest.fixture
def schedule_id() -> str:
    return f"it.runner.{uuid.uuid4().hex[:12]}"


@pytest.fixture(autouse=True)
def _clean(runner_engine: Engine) -> Iterator[None]:
    register_job_definitions()
    ScriptedSession.script = []
    yield
    ScriptedSession.script = []
    with runner_engine.begin() as conn:
        conn.execute(delete(Job).where(Job.dedup_key.like("it.runner.%")))


@pytest.fixture
def factory(runner_engine: Engine) -> sessionmaker[ScriptedSession]:
    return sessionmaker(bind=runner_engine, class_=ScriptedSession, expire_on_commit=False)


def _definition(schedule_id: str) -> ScheduleDefinition:
    return ScheduleDefinition(
        id=schedule_id,
        job_type=DEMO_JOB_TYPE,
        payload={"scenario": "success"},
        interval_seconds=60,
        max_attempts=1,
        misfire_grace_seconds=30,
    )


def _job_func(
    definition: ScheduleDefinition,
    factory: Callable[[], Session],
    *,
    stop: threading.Event | None = None,
    **kw: Any,
) -> Callable[[], FireOutcome]:
    """Register on a real (never started) scheduler and return the job's ``func``."""
    scheduler = build_scheduler()
    SchedulerRunner(
        Settings(database_url="postgresql+psycopg://u:p@localhost/x", scheduler_demo_enabled=True),
        (definition,),
        session_factory=factory,
        stop=stop or threading.Event(),
        now_fn=lambda: _NOW,
        **kw,
    ).register_jobs(scheduler)
    job = scheduler.get_job(definition.id)
    assert job is not None
    return job.func  # type: ignore[no-any-return]


def _rows(engine: Engine, schedule_id: str) -> list[Job]:
    with Session(engine, expire_on_commit=False) as s:
        return list(s.scalars(select(Job).where(Job.dedup_key.like(f"{schedule_id}:%"))))


def test_registered_job_enqueues_one_job_with_slot_key(
    runner_engine: Engine, factory: sessionmaker[ScriptedSession], schedule_id: str
) -> None:
    func = _job_func(_definition(schedule_id), factory, wait=lambda _d: False)
    assert func() is FireOutcome.ENQUEUED
    (row,) = _rows(runner_engine, schedule_id)
    assert row.dedup_key == f"{schedule_id}:{_SLOT}"
    assert row.job_type == DEMO_JOB_TYPE


def test_second_invocation_same_slot_is_duplicate(
    runner_engine: Engine, factory: sessionmaker[ScriptedSession], schedule_id: str
) -> None:
    func = _job_func(_definition(schedule_id), factory)
    assert func() is FireOutcome.ENQUEUED
    assert func() is FireOutcome.DUPLICATE
    assert len(_rows(runner_engine, schedule_id)) == 1


def test_two_schedulers_racing_one_slot_create_one_row(
    runner_engine: Engine, factory: sessionmaker[ScriptedSession], schedule_id: str
) -> None:
    definition = _definition(schedule_id)
    funcs = [_job_func(definition, factory), _job_func(definition, factory)]
    barrier = threading.Barrier(2, timeout=10)
    outcomes: list[FireOutcome] = []
    errors: list[BaseException] = []

    def run(func: Callable[[], FireOutcome]) -> None:
        try:
            barrier.wait()
            outcomes.append(func())
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(f,)) for f in funcs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors
    assert sorted(outcomes) == sorted([FireOutcome.ENQUEUED, FireOutcome.DUPLICATE])
    assert len(_rows(runner_engine, schedule_id)) == 1


def test_infrastructure_error_then_success_keeps_the_key(
    runner_engine: Engine,
    factory: sessionmaker[ScriptedSession],
    schedule_id: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ScriptedSession.script = ["fail_before", "fail_before"]
    delays: list[float] = []

    def wait(delay: float) -> bool:
        delays.append(delay)
        return False

    func = _job_func(
        _definition(schedule_id),
        factory,
        wait=wait,
    )
    with caplog.at_level(logging.INFO, logger="app.scheduler.enqueue"):
        assert func() is FireOutcome.ENQUEUED
    assert delays == [1.0, 2.0]
    (row,) = _rows(runner_engine, schedule_id)
    assert row.dedup_key == f"{schedule_id}:{_SLOT}"
    assert caplog.text.count(f"slot={_SLOT}") >= 3  # same slot on every attempt


def test_stop_during_retry_wait_returns_stopped_without_row(
    runner_engine: Engine,
    factory: sessionmaker[ScriptedSession],
    schedule_id: str,
) -> None:
    ScriptedSession.script = ["fail_before"] * 5
    stop = threading.Event()

    def wait(_delay: float) -> bool:
        stop.set()
        return True

    func = _job_func(_definition(schedule_id), factory, stop=stop, wait=wait)
    assert func() is FireOutcome.STOPPED
    assert _rows(runner_engine, schedule_id) == []


def test_enqueued_job_is_executed_by_the_worker_not_the_scheduler(
    runner_engine: Engine, factory: sessionmaker[ScriptedSession], schedule_id: str
) -> None:
    with runner_engine.begin() as conn:
        conn.execute(text("DELETE FROM jobs"))
    func = _job_func(_definition(schedule_id), factory)
    assert func() is FireOutcome.ENQUEUED
    (pending,) = _rows(runner_engine, schedule_id)
    assert pending.status != STATUS_SUCCEEDED  # the scheduler only produced the job
    worker = Worker(
        sessionmaker(bind=runner_engine, expire_on_commit=False),
        build_handler_registry(),
        WorkerConfig(
            worker_id="sched-runner-it",
            poll_interval=2.0,
            recovery_interval=60.0,
            backoff_base=1.0,
            backoff_cap=30.0,
        ),
        persist_sleep=lambda _s: None,
    )
    assert worker.run_once() is Outcome.SUCCEEDED
    (row,) = _rows(runner_engine, schedule_id)
    assert row.status == STATUS_SUCCEEDED
    assert row.attempts == 1
