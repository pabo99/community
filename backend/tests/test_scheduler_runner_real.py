"""The runner against a REAL ``BackgroundScheduler`` that never fires a job."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import Any

import pytest
from app.config import Settings
from app.jobs.definitions import register_job_definitions
from app.scheduler.enqueue import FireOutcome
from app.scheduler.runner import SchedulerRunner, build_scheduler
from app.scheduler.schedules import ScheduleDefinition, build_schedules
from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.exc import OperationalError

_URL = "postgresql+psycopg://user:pw@localhost:5432/community_unit"
_NOW = datetime(2026, 10, 4, 12, 0, 5, tzinfo=UTC)


@pytest.fixture
def definition() -> ScheduleDefinition:
    register_job_definitions()
    settings = Settings(database_url=_URL, scheduler_demo_enabled=True)
    (only,) = build_schedules(settings)
    return only


def _runner(definition: ScheduleDefinition, session_factory: Any, **kw: Any) -> SchedulerRunner:
    return SchedulerRunner(
        Settings(database_url=_URL, scheduler_demo_enabled=True, scheduler_enqueue_max_attempts=1),
        (definition,),
        session_factory=session_factory,
        stop=threading.Event(),
        **kw,
    )


def _unused() -> Any:
    raise AssertionError("jobs must not fire in this test")


def test_construction_and_registration(definition: ScheduleDefinition) -> None:
    scheduler = build_scheduler()
    _runner(definition, _unused).register_jobs(scheduler)
    scheduler.start(paused=True)  # public API; jobs can never fire while paused
    try:
        assert str(scheduler.timezone) == "UTC"
        assert isinstance(scheduler._jobstores["default"], MemoryJobStore)
        executor = scheduler._executors["default"]
        assert isinstance(executor, ThreadPoolExecutor)
        assert executor._pool._max_workers == 2
        job = scheduler.get_job(definition.id)
        assert job is not None
        assert isinstance(job.trigger, IntervalTrigger)
        assert job.trigger.interval.total_seconds() == definition.interval_seconds
        assert job.coalesce is True
        assert job.max_instances == 1
        assert job.misfire_grace_time == definition.misfire_grace_seconds
        next_fire = job.trigger.get_next_fire_time(None, _NOW)
        assert next_fire is not None
        assert next_fire.utcoffset().total_seconds() == 0
        assert next_fire.timestamp() % definition.interval_seconds == 0
        assert next_fire > _NOW
    finally:
        scheduler.shutdown(wait=True)


def test_paused_lifecycle_leaks_no_threads(definition: ScheduleDefinition) -> None:
    before = set(threading.enumerate())
    scheduler = build_scheduler()
    _runner(definition, _unused).register_jobs(scheduler)
    scheduler.start(paused=True)
    scheduler.shutdown(wait=True)
    assert set(threading.enumerate()) == before


def test_registered_job_func_wires_fire_end_to_end(definition: ScheduleDefinition) -> None:
    calls: list[int] = []

    def failing_session() -> Any:
        calls.append(1)
        raise OperationalError("INSERT", {}, Exception("x"))

    scheduler = build_scheduler()
    runner = _runner(definition, failing_session, now_fn=lambda: _NOW)
    runner.register_jobs(scheduler)
    job = scheduler.get_job(definition.id)  # pending job; scheduler never started
    assert job is not None
    assert job.func() is FireOutcome.EXHAUSTED  # max_attempts=1: one attempt, no wait
    assert calls == [1]
