"""``fire`` against the isolated PostgreSQL test database (no real-time waits).

Scheduler = producer only: the enqueued job is executed by the existing worker.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from app.jobs.definitions import register_job_definitions
from app.jobs.demo import DEMO_JOB_TYPE
from app.models.job import STATUS_SUCCEEDED, Job
from app.scheduler.enqueue import FireOutcome, fire
from app.scheduler.schedules import ScheduleDefinition
from app.worker.handlers import build_handler_registry
from app.worker.runner import Outcome, Worker, WorkerConfig
from sqlalchemy import Engine, create_engine, delete, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

pytestmark = pytest.mark.integration

_LOCK_TIMEOUT_MS = 10000
_STATEMENT_TIMEOUT_MS = 15000
_START = datetime(2026, 10, 4, 12, 0, 0, tzinfo=UTC)


class ScriptedSession(Session):
    """``commit`` follows a class-level script (``ok``, ``fail_before``, ``fail_after``)."""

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
def sched_engine(test_database_url: str, migrated_engine: Engine) -> Iterator[Engine]:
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
    return f"it.{uuid.uuid4().hex[:12]}"


@pytest.fixture(autouse=True)
def _clean(sched_engine: Engine) -> Iterator[None]:
    register_job_definitions()
    ScriptedSession.script = []
    yield
    ScriptedSession.script = []
    with sched_engine.begin() as conn:
        conn.execute(delete(Job).where(Job.dedup_key.like("it.%")))


@pytest.fixture
def factory(sched_engine: Engine) -> sessionmaker[ScriptedSession]:
    return sessionmaker(bind=sched_engine, class_=ScriptedSession, expire_on_commit=False)


def _definition(schedule_id: str, **kw: object) -> ScheduleDefinition:
    base: dict[str, object] = {
        "id": schedule_id,
        "job_type": DEMO_JOB_TYPE,
        "payload": {"scenario": "success"},
        "interval_seconds": 60,
        "max_attempts": 1,
        "misfire_grace_seconds": 30,
    }
    base.update(kw)
    return ScheduleDefinition(**base)  # type: ignore[arg-type]


def _fire(
    definition: ScheduleDefinition,
    factory: sessionmaker[ScriptedSession],
    now: datetime = _START,
    **kw: object,
) -> FireOutcome:
    args: dict[str, object] = {
        "session_factory": factory,
        "stop": threading.Event(),
        "now_fn": lambda: now,
        "wait": lambda delay: False,
        "base_delay_s": 1.0,
        "cap_delay_s": 10.0,
        "max_attempts": 5,
    }
    args.update(kw)
    return fire(definition, **args)  # type: ignore[arg-type]


def _rows(engine: Engine, prefix: str) -> list[Job]:
    with Session(engine, expire_on_commit=False) as s:
        return list(s.scalars(select(Job).where(Job.dedup_key.like(f"{prefix}%"))))


def test_enqueued_with_slot_key(
    sched_engine: Engine, factory: sessionmaker[ScriptedSession], schedule_id: str
) -> None:
    d = _definition(schedule_id)
    assert _fire(d, factory, _START + timedelta(seconds=3)) is FireOutcome.ENQUEUED
    (row,) = _rows(sched_engine, schedule_id)
    assert row.dedup_key == f"{schedule_id}:20261004T120000Z"
    assert row.job_type == DEMO_JOB_TYPE
    assert row.payload["scenario"] == "success"  # normalized by the demo model
    assert row.max_attempts == 1


def test_second_fire_is_duplicate_and_row_unchanged(
    sched_engine: Engine, factory: sessionmaker[ScriptedSession], schedule_id: str
) -> None:
    d = _definition(schedule_id)
    assert _fire(d, factory) is FireOutcome.ENQUEUED
    (before,) = _rows(sched_engine, schedule_id)
    assert _fire(d, factory) is FireOutcome.DUPLICATE
    (after,) = _rows(sched_engine, schedule_id)
    assert (after.id, after.status, after.run_at, after.payload, after.attempts) == (
        before.id,
        before.status,
        before.run_at,
        before.payload,
        before.attempts,
    )


def test_concurrent_fires_single_row(
    sched_engine: Engine, factory: sessionmaker[ScriptedSession], schedule_id: str
) -> None:
    d = _definition(schedule_id)
    barrier = threading.Barrier(2, timeout=10)
    outcomes: list[FireOutcome] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            barrier.wait()
            outcomes.append(_fire(d, factory))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors
    assert sorted(outcomes) == sorted([FireOutcome.ENQUEUED, FireOutcome.DUPLICATE])
    assert len(_rows(sched_engine, schedule_id)) == 1


@pytest.mark.parametrize("failures", [1, 2])
def test_infrastructure_error_then_success(
    sched_engine: Engine,
    factory: sessionmaker[ScriptedSession],
    schedule_id: str,
    failures: int,
) -> None:
    ScriptedSession.script = ["fail_before"] * failures
    delays: list[float] = []

    def wait(delay: float) -> bool:
        delays.append(delay)
        return False

    assert _fire(_definition(schedule_id), factory, wait=wait) is FireOutcome.ENQUEUED
    assert delays == [1.0, 2.0][:failures]
    (row,) = _rows(sched_engine, schedule_id)
    assert row.dedup_key == f"{schedule_id}:20261004T120000Z"


def test_lost_acknowledgement_resolves_as_duplicate(
    sched_engine: Engine, factory: sessionmaker[ScriptedSession], schedule_id: str
) -> None:
    ScriptedSession.script = ["fail_after"]
    assert _fire(_definition(schedule_id), factory) is FireOutcome.DUPLICATE
    assert len(_rows(sched_engine, schedule_id)) == 1


def test_retry_crossing_slot_boundary_keeps_original_slot(
    sched_engine: Engine, factory: sessionmaker[ScriptedSession], schedule_id: str
) -> None:
    ScriptedSession.script = ["fail_before", "fail_before"]
    clock = {"now": _START + timedelta(seconds=0.1)}

    def wait(delay: float) -> bool:
        clock["now"] += timedelta(seconds=40)
        return False

    outcome = fire(
        _definition(schedule_id),
        session_factory=factory,
        stop=threading.Event(),
        now_fn=lambda: clock["now"],
        wait=wait,
        base_delay_s=1.0,
        cap_delay_s=10.0,
        max_attempts=5,
    )
    assert outcome is FireOutcome.ENQUEUED
    assert clock["now"] > _START + timedelta(seconds=60)
    (row,) = _rows(sched_engine, schedule_id)
    assert row.dedup_key == f"{schedule_id}:20261004T120000Z"


def test_distinct_schedules_and_slots_create_distinct_rows(
    sched_engine: Engine, factory: sessionmaker[ScriptedSession], schedule_id: str
) -> None:
    a = _definition(schedule_id + "a")
    b = _definition(schedule_id + "b")
    for d, now in ((a, _START), (a, _START + timedelta(seconds=60)), (b, _START)):
        assert _fire(d, factory, now) is FireOutcome.ENQUEUED
    keys = {r.dedup_key for r in _rows(sched_engine, schedule_id)}
    assert keys == {
        f"{schedule_id}a:20261004T120000Z",
        f"{schedule_id}a:20261004T120100Z",
        f"{schedule_id}b:20261004T120000Z",
    }


def test_enqueued_job_is_executed_by_worker(
    sched_engine: Engine, factory: sessionmaker[ScriptedSession], schedule_id: str
) -> None:
    with sched_engine.begin() as conn:
        conn.execute(text("DELETE FROM jobs"))
    assert _fire(_definition(schedule_id), factory) is FireOutcome.ENQUEUED
    config = WorkerConfig(
        worker_id="sched-it-worker",
        poll_interval=2.0,
        recovery_interval=60.0,
        backoff_base=1.0,
        backoff_cap=30.0,
    )
    worker = Worker(
        sessionmaker(bind=sched_engine, expire_on_commit=False),
        build_handler_registry(),
        config,
        persist_sleep=lambda _s: None,
    )
    assert worker.run_once() is Outcome.SUCCEEDED
    (row,) = _rows(sched_engine, schedule_id)
    assert row.status == STATUS_SUCCEEDED
    assert row.attempts == 1


def test_residual_limitation_stalled_callback_shifts_slot_and_suppresses_next(
    sched_engine: Engine, factory: sessionmaker[ScriptedSession], schedule_id: str
) -> None:
    """DOCUMENTED residual limitation, pinned against real PostgreSQL: a callback
    intended for slot S that reads now = R + I + 1 s is keyed S+1; the genuine S+1
    callback is a duplicate. One row exists, with the S+1 key, and none with S."""
    d = _definition(schedule_id)
    stalled = _fire(d, factory, _START + timedelta(seconds=61))
    genuine = _fire(d, factory, _START + timedelta(seconds=60, milliseconds=200))
    assert stalled is FireOutcome.ENQUEUED
    assert genuine is FireOutcome.DUPLICATE
    (row,) = _rows(sched_engine, schedule_id)
    assert row.dedup_key == f"{schedule_id}:20261004T120100Z"
    assert f"{schedule_id}:20261004T120000Z" not in {
        r.dedup_key for r in _rows(sched_engine, schedule_id)
    }
