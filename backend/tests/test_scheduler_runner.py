"""Unit tests for the scheduler runner using an injected fake scheduler."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from app.config import Settings
from app.jobs.definitions import register_job_definitions
from app.scheduler import runner as runner_module
from app.scheduler.enqueue import FireOutcome
from app.scheduler.runner import SchedulerRunner
from app.scheduler.schedules import (
    ScheduleDefinition,
    build_schedules,
    build_trigger,
    job_options,
)
from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_MAX_INSTANCES,
    EVENT_JOB_MISSED,
)
from sqlalchemy.exc import OperationalError

from tests._scheduler_fakes import SECRET, EventOrder, FakeScheduler

_URL = "postgresql+psycopg://user:pw@localhost:5432/community_unit"
_NOW = datetime(2026, 10, 4, 12, 0, 5, tzinfo=UTC)


def _settings(**kw: Any) -> Settings:
    return Settings(database_url=_URL, scheduler_demo_enabled=True, **kw)


@pytest.fixture
def definitions() -> tuple[ScheduleDefinition, ...]:
    register_job_definitions()
    return build_schedules(_settings())


@pytest.fixture
def order() -> Iterator[list[str]]:
    seen: list[str] = []
    handler = EventOrder(seen)
    log = logging.getLogger("app.scheduler.runner")
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)
    yield seen
    log.removeHandler(handler)


def _no_session() -> Any:
    raise AssertionError("session factory must not be used")


def _runner(
    definitions: tuple[ScheduleDefinition, ...],
    scheduler: FakeScheduler,
    stop: threading.Event,
    *,
    settings: Settings | None = None,
    session_factory: Any = _no_session,
    dispose: Any = None,
    **kw: Any,
) -> SchedulerRunner:
    return SchedulerRunner(
        settings or _settings(),
        definitions,
        session_factory=session_factory,
        stop=stop,
        dispose=dispose,
        scheduler_factory=lambda: scheduler,
        **kw,
    )


def test_registers_exactly_enabled_definitions_with_registry_options(
    definitions: tuple[ScheduleDefinition, ...],
) -> None:
    scheduler = FakeScheduler()
    stop = threading.Event()
    stop.set()
    assert _runner(definitions, scheduler, stop).run() == 0
    assert len(scheduler.jobs) == len(definitions) == 1
    definition = definitions[0]
    _func, kwargs = scheduler.jobs[0]
    expected_trigger = build_trigger(definition)
    assert kwargs.pop("trigger").interval == expected_trigger.interval
    assert kwargs == job_options(definition)
    assert kwargs["id"] == definition.id
    assert kwargs["misfire_grace_time"] == definition.misfire_grace_seconds
    assert kwargs["coalesce"] is True
    assert kwargs["max_instances"] == 1
    assert kwargs["replace_existing"] is True
    assert str(expected_trigger.timezone) == "UTC"


def test_nothing_registered_when_no_definitions() -> None:
    scheduler = FakeScheduler()
    stop = threading.Event()
    stop.set()
    assert _runner((), scheduler, stop).run() == 0
    assert scheduler.jobs == []


def test_listener_registered_with_public_event_mask(
    definitions: tuple[ScheduleDefinition, ...],
) -> None:
    scheduler = FakeScheduler()
    stop = threading.Event()
    stop.set()
    _runner(definitions, scheduler, stop).run()
    ((_callback, mask),) = scheduler.listeners
    assert mask == EVENT_JOB_MISSED | EVENT_JOB_MAX_INSTANCES | EVENT_JOB_ERROR


def test_startup_and_shutdown_order(
    definitions: tuple[ScheduleDefinition, ...], order: list[str]
) -> None:
    scheduler = FakeScheduler(order)
    stop = threading.Event()
    stop.set()
    code = _runner(definitions, scheduler, stop, dispose=lambda: order.append("dispose")).run()
    assert code == 0
    assert order == [
        "add_listener",
        "add_job",
        "log:schedule_registered",
        "start",
        "log:scheduler_started",
        "log:scheduler_stopping",
        "shutdown",
        "dispose",
        "log:scheduler_stopped",
    ]
    assert scheduler.shutdown_args == [True]


def test_blocks_until_stop_is_set(definitions: tuple[ScheduleDefinition, ...]) -> None:
    stop = threading.Event()
    seen: list[bool] = []
    scheduler = FakeScheduler(on_start=lambda _s: stop.set())
    scheduler.on_shutdown = lambda _s: seen.append(stop.is_set())
    assert _runner(definitions, scheduler, stop).run() == 0
    assert seen == [True]


def test_job_wrapper_invokes_fire_with_injected_dependencies(
    definitions: tuple[ScheduleDefinition, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[ScheduleDefinition, dict[str, Any]]] = []

    def fake_fire(definition: ScheduleDefinition, **kwargs: Any) -> FireOutcome:
        calls.append((definition, kwargs))
        return FireOutcome.ENQUEUED

    monkeypatch.setattr(runner_module, "fire", fake_fire)
    stop = threading.Event()
    waited: list[float] = []

    def wait(delay: float) -> bool:
        waited.append(delay)
        return False

    settings = _settings(
        scheduler_db_retry_base_seconds=0.5,
        scheduler_db_retry_cap_seconds=2.0,
        scheduler_enqueue_max_attempts=3,
    )
    factory = object()
    runner = _runner(
        definitions,
        FakeScheduler(),
        stop,
        settings=settings,
        session_factory=factory,
        now_fn=lambda: _NOW,
        wait=wait,
    )
    assert runner.make_job(definitions[0])() is FireOutcome.ENQUEUED
    ((definition, kwargs),) = calls
    assert definition is definitions[0]
    assert kwargs["session_factory"] is factory
    assert kwargs["stop"] is stop
    assert kwargs["now_fn"]() == _NOW
    assert kwargs["wait"] is wait
    assert (kwargs["base_delay_s"], kwargs["cap_delay_s"], kwargs["max_attempts"]) == (0.5, 2.0, 3)


def test_job_wrapper_never_raises(
    definitions: tuple[ScheduleDefinition, ...],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(*_a: Any, **_k: Any) -> FireOutcome:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(runner_module, "fire", broken)
    runner = _runner(definitions, FakeScheduler(), threading.Event())
    with caplog.at_level(logging.INFO, logger="app.scheduler.runner"):
        assert runner.make_job(definitions[0])() is FireOutcome.ERROR
    assert "event=job_callback_error" in caplog.text
    assert "exc_class=RuntimeError" in caplog.text
    assert SECRET not in caplog.text


def test_shutdown_timeout_logs_and_returns_promptly(
    definitions: tuple[ScheduleDefinition, ...],
    order: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    gate = threading.Event()
    scheduler = FakeScheduler(order, shutdown_gate=gate)
    stop = threading.Event()
    stop.set()
    settings = _settings(scheduler_shutdown_timeout_seconds=0.05)
    try:
        with caplog.at_level(logging.INFO, logger="app.scheduler.runner"):
            code = _runner(
                definitions, scheduler, stop, settings=settings, dispose=lambda: order.append("d")
            ).run()
        assert code == 0  # documented: abandoned enqueue is idempotent, no catch-up
        assert "event=scheduler_shutdown_timeout" in caplog.text
        assert order[-3:] == ["log:scheduler_shutdown_timeout", "d", "log:scheduler_stopped"]
    finally:
        gate.set()


@pytest.mark.parametrize("fail_on", ["add_job", "add_listener", "start"])
def test_startup_failures_clean_up_without_leaking_message(
    definitions: tuple[ScheduleDefinition, ...],
    fail_on: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    scheduler = FakeScheduler(fail_on=fail_on)
    disposed: list[bool] = []
    stop = threading.Event()
    with caplog.at_level(logging.DEBUG, logger="app.scheduler.runner"):
        code = _runner(definitions, scheduler, stop, dispose=lambda: disposed.append(True)).run()
    assert code == 1
    assert disposed == [True]
    # A scheduler is shut down (without waiting) only once start() was attempted.
    assert scheduler.shutdown_args == ([False] if fail_on == "start" else [])
    assert "event=scheduler_startup_failed" in caplog.text
    assert "exc_class=RuntimeError" in caplog.text
    assert SECRET not in caplog.text
    assert "event=scheduler_started" not in caplog.text


@pytest.mark.parametrize("interrupt_on", ["add_job", "add_listener", "start"])
def test_interrupted_startup_cleans_up_once_and_propagates(
    definitions: tuple[ScheduleDefinition, ...], interrupt_on: str
) -> None:
    scheduler = FakeScheduler(interrupt_on=interrupt_on)
    disposed: list[bool] = []
    with pytest.raises(KeyboardInterrupt):
        _runner(
            definitions, scheduler, threading.Event(), dispose=lambda: disposed.append(True)
        ).run()
    assert disposed == [True]
    assert scheduler.shutdown_args == ([False] if interrupt_on == "start" else [])


def test_scheduler_factory_failure_disposes_and_returns_1(
    definitions: tuple[ScheduleDefinition, ...], caplog: pytest.LogCaptureFixture
) -> None:
    disposed: list[bool] = []

    def factory() -> FakeScheduler:
        raise RuntimeError(SECRET)

    runner = SchedulerRunner(
        _settings(),
        definitions,
        session_factory=_no_session,
        stop=threading.Event(),
        dispose=lambda: disposed.append(True),
        scheduler_factory=factory,
    )
    with caplog.at_level(logging.DEBUG, logger="app.scheduler.runner"):
        assert runner.run() == 1
    assert disposed == [True]
    assert SECRET not in caplog.text


def test_dispose_failure_does_not_change_exit_code(
    definitions: tuple[ScheduleDefinition, ...], caplog: pytest.LogCaptureFixture
) -> None:
    def broken_dispose() -> None:
        raise RuntimeError(SECRET)

    stop = threading.Event()
    stop.set()
    with caplog.at_level(logging.DEBUG, logger="app.scheduler.runner"):
        assert _runner(definitions, FakeScheduler(), stop, dispose=broken_dispose).run() == 0
    assert SECRET not in caplog.text


@pytest.mark.parametrize(
    ("code", "event"),
    [
        (EVENT_JOB_MISSED, "job_missed_by_scheduler"),
        (EVENT_JOB_MAX_INSTANCES, "job_skipped_max_instances"),
        (EVENT_JOB_ERROR, "job_callback_error"),
    ],
)
def test_scheduler_listener_logs_bounded_events(
    definitions: tuple[ScheduleDefinition, ...],
    code: int,
    event: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    scheduler = FakeScheduler()
    stop = threading.Event()
    stop.set()
    _runner(definitions, scheduler, stop).run()
    callback = scheduler.listeners[0][0]
    apscheduler_event = SimpleNamespace(
        code=code,
        job_id="demo.deterministic.periodic",
        exception=ValueError(SECRET),
        traceback=f"Traceback ... {SECRET}",
    )
    with caplog.at_level(logging.INFO, logger="app.scheduler.runner"):
        callback(apscheduler_event)
    assert f"event={event}" in caplog.text
    assert "schedule_id=demo.deterministic.periodic" in caplog.text
    assert SECRET not in caplog.text
    assert "Traceback" not in caplog.text
    if code == EVENT_JOB_ERROR:
        assert "exc_class=ValueError" in caplog.text


def test_pending_retry_wait_is_interrupted_by_stop_during_shutdown(
    definitions: tuple[ScheduleDefinition, ...],
) -> None:
    """An in-flight fire() inside shutdown(wait=True) aborts its retry wait."""
    attempts: list[int] = []

    def failing_session() -> Any:
        attempts.append(1)
        raise OperationalError("INSERT", {}, Exception(SECRET))

    stop = threading.Event()
    outcomes: list[FireOutcome] = []
    holder: dict[str, SchedulerRunner] = {}

    def in_flight(_s: FakeScheduler) -> None:
        outcomes.append(holder["runner"].make_job(definitions[0])())

    scheduler = FakeScheduler(on_start=lambda _s: stop.set(), on_shutdown=in_flight)
    runner = _runner(
        definitions, scheduler, stop, session_factory=failing_session, now_fn=lambda: _NOW
    )
    holder["runner"] = runner
    assert runner.run() == 0
    assert outcomes == [FireOutcome.STOPPED]
    assert len(attempts) == 1  # no further attempts after stop


def test_injected_wait_that_sets_stop_ends_retries(
    definitions: tuple[ScheduleDefinition, ...],
) -> None:
    attempts: list[int] = []

    def failing_session() -> Any:
        attempts.append(1)
        raise OperationalError("INSERT", {}, Exception("x"))

    stop = threading.Event()

    def wait(_delay: float) -> bool:
        stop.set()
        return True

    outcomes: list[FireOutcome] = []
    holder: dict[str, SchedulerRunner] = {}
    scheduler = FakeScheduler(
        on_start=lambda _s: outcomes.append(holder["runner"].make_job(definitions[0])())
    )
    runner = _runner(
        definitions,
        scheduler,
        stop,
        session_factory=failing_session,
        now_fn=lambda: _NOW,
        wait=wait,
    )
    holder["runner"] = runner
    assert runner.run() == 0
    assert outcomes == [FireOutcome.STOPPED]
    assert len(attempts) == 1
    assert stop.is_set()
