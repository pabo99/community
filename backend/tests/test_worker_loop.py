"""Unit tests for the worker loop (no database, no real sleeps)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import NoReturn

import pytest
from app.worker.handlers import HandlerRegistry
from app.worker.runner import (
    Outcome,
    Worker,
    WorkerConfig,
    infra_delay,
    is_connection_level,
    is_infra_error,
)
from sqlalchemy.exc import (
    DisconnectionError,
    IntegrityError,
    InterfaceError,
    OperationalError,
    ProgrammingError,
)

CONFIG = WorkerConfig(
    worker_id="w",
    poll_interval=2.0,
    recovery_interval=60.0,
    backoff_base=1.0,
    backoff_cap=30.0,
)


def _no_session() -> NoReturn:
    raise AssertionError("session_factory must not be used")


class FakeWorker(Worker):
    def __init__(
        self,
        steps: list[Outcome | BaseException],
        *,
        stop: threading.Event,
        stop_after: int | None = None,
        dispose: Callable[[], None] | None = None,
        last_exc: BaseException | None = None,
    ) -> None:
        super().__init__(_no_session, HandlerRegistry(), CONFIG, dispose=dispose)
        self.steps = list(steps)
        self.stop = stop
        self.stop_after = stop_after
        self.calls = 0
        self.recover_calls = 0
        self.recover_error: BaseException | None = None
        self.on_run: Callable[[], None] | None = None
        self._last_infra_exc = last_exc

    def run_once(self) -> Outcome:
        self.calls += 1
        if self.on_run:
            self.on_run()
        if self.stop_after is not None and self.calls >= self.stop_after:
            self.stop.set()
        step = self.steps.pop(0) if self.steps else Outcome.IDLE
        if isinstance(step, BaseException):
            raise step
        return step

    def recover_stale(self) -> int:
        self.recover_calls += 1
        if self.recover_error is not None:
            err, self.recover_error = self.recover_error, None
            raise err
        return 0


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Waiter:
    def __init__(self, stop: threading.Event, stop_after: int) -> None:
        self.delays: list[float] = []
        self.stop = stop
        self.stop_after = stop_after

    def __call__(self, delay: float) -> bool:
        self.delays.append(delay)
        if len(self.delays) >= self.stop_after:
            self.stop.set()
        return self.stop.is_set()


def _op() -> OperationalError:
    return OperationalError("select 1", {}, Exception("secret-password"))


def test_idle_waits_poll_interval() -> None:
    stop = threading.Event()
    worker = FakeWorker([], stop=stop)
    waiter = Waiter(stop, 3)
    worker.run_forever(stop, wait=waiter, monotonic=Clock())
    assert waiter.delays == [2.0, 2.0, 2.0]


def test_busy_drains_without_waiting() -> None:
    stop = threading.Event()
    worker = FakeWorker([Outcome.SUCCEEDED] * 4, stop=stop, stop_after=4)
    waiter = Waiter(stop, 99)
    worker.run_forever(stop, wait=waiter, monotonic=Clock())
    assert worker.calls == 4
    assert waiter.delays == []


def test_recovery_on_startup_and_by_cadence_while_busy() -> None:
    stop = threading.Event()
    clock = Clock()
    worker = FakeWorker([Outcome.SUCCEEDED] * 10, stop=stop, stop_after=10)

    def tick() -> None:
        clock.now += 30.0

    worker.on_run = tick
    worker.run_forever(stop, wait=Waiter(stop, 99), monotonic=clock)
    # t=0 startup, then 60, 120, 180, 240 -> every 2 jobs.
    assert worker.recover_calls == 5


def test_infra_backoff_sequence_and_reset() -> None:
    stop = threading.Event()
    errors: list[Outcome | BaseException] = [_op() for _ in range(7)]
    worker = FakeWorker([*errors, Outcome.SUCCEEDED, _op(), Outcome.IDLE], stop=stop)
    waiter = Waiter(stop, 9)
    worker.run_forever(stop, wait=waiter, monotonic=Clock())
    assert waiter.delays[:7] == [1, 2, 4, 8, 16, 30, 30]
    assert waiter.delays[7] == 1  # the SUCCEEDED iteration drains without waiting; reset
    assert waiter.delays[8] == 2.0  # idle poll


def test_result_not_recorded_counts_as_failure() -> None:
    stop = threading.Event()
    worker = FakeWorker(
        [Outcome.RESULT_NOT_RECORDED, Outcome.RESULT_NOT_RECORDED], stop=stop, last_exc=_op()
    )
    waiter = Waiter(stop, 2)
    worker.run_forever(stop, wait=waiter, monotonic=Clock())
    assert waiter.delays == [1.0, 2.0]


def test_stop_preset_does_nothing(caplog: pytest.LogCaptureFixture) -> None:
    stop = threading.Event()
    stop.set()
    worker = FakeWorker([], stop=stop)
    with caplog.at_level(logging.INFO, logger="app.worker"):
        worker.run_forever(stop, wait=Waiter(stop, 1), monotonic=Clock())
    assert worker.calls == 0
    assert worker.recover_calls == 0
    text = caplog.text
    for name in ("worker_started", "no_handlers_registered", "worker_stopping", "worker_stopped"):
        assert f"event={name}" in text


def test_stop_during_wait_exits_at_once() -> None:
    stop = threading.Event()
    worker = FakeWorker([], stop=stop)
    waiter = Waiter(stop, 1)
    worker.run_forever(stop, wait=waiter, monotonic=Clock())
    assert worker.calls == 1
    assert waiter.delays == [2.0]


def test_stop_during_run_once_no_further_claim() -> None:
    stop = threading.Event()
    worker = FakeWorker([Outcome.SUCCEEDED, Outcome.SUCCEEDED], stop=stop, stop_after=1)
    worker.run_forever(stop, wait=Waiter(stop, 99), monotonic=Clock())
    assert worker.calls == 1


@pytest.fixture
def disposals() -> list[int]:
    return []


def test_dispose_at_threshold_multiples(disposals: list[int]) -> None:
    stop = threading.Event()
    worker = FakeWorker(
        [_op() for _ in range(11)],
        stop=stop,
        dispose=lambda: disposals.append(1),
    )
    waiter = Waiter(stop, 11)
    # Track failure count at each dispose via waiter ordering.
    seen: list[int] = []
    worker._dispose = lambda: seen.append(len(waiter.delays) + 1)
    worker.run_forever(stop, wait=waiter, monotonic=Clock())
    assert seen == [5, 10]


def test_never_dispose_for_programming_error_or_below_threshold() -> None:
    stop = threading.Event()
    seen: list[int] = []
    prog = ProgrammingError("select 1", {}, Exception("x"))
    worker = FakeWorker([prog for _ in range(10)], stop=stop, dispose=lambda: seen.append(1))
    worker.run_forever(stop, wait=Waiter(stop, 10), monotonic=Clock())
    assert seen == []

    stop2 = threading.Event()
    worker2 = FakeWorker([_op() for _ in range(4)], stop=stop2, dispose=lambda: seen.append(1))
    worker2.run_forever(stop2, wait=Waiter(stop2, 4), monotonic=Clock())
    assert seen == []


def test_recover_failure_does_not_advance_cadence() -> None:
    stop = threading.Event()
    worker = FakeWorker([], stop=stop)
    worker.recover_error = _op()
    waiter = Waiter(stop, 2)
    worker.run_forever(stop, wait=waiter, monotonic=Clock())
    # First loop: recover fails -> backoff (no claim). Second loop retries recovery.
    assert worker.recover_calls == 2
    assert worker.calls == 1
    assert waiter.delays[0] == 1.0


@pytest.mark.parametrize(
    ("exc", "infra", "conn"),
    [
        (_op(), True, True),
        (InterfaceError("s", {}, Exception()), True, True),
        (DisconnectionError("x"), True, True),
        (ProgrammingError("s", {}, Exception()), True, False),
        (IntegrityError("s", {}, Exception()), True, False),
        (ValueError("x"), False, False),
        (RuntimeError("x"), False, False),
    ],
)
def test_classification(exc: BaseException, infra: bool, conn: bool) -> None:
    assert is_infra_error(exc) is infra
    assert is_connection_level(exc) is conn


def test_infra_delay() -> None:
    assert [infra_delay(n, 1.0, 30.0) for n in (1, 2, 3, 6, 7)] == [1, 2, 4, 30, 30]
