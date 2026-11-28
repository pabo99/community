"""Unit tests for enqueue-on-fire with a scripted fake queue (no DB, no sleeps)."""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta
from types import TracebackType
from typing import Any

import pytest
from app.scheduler import enqueue as enqueue_module
from app.scheduler.enqueue import FireOutcome, fire
from app.scheduler.schedules import ScheduleDefinition
from app.services.jobs.errors import JobDedupKeyError, JobPayloadError, JobTypeError
from app.services.jobs.queue import EnqueueOnceResult
from sqlalchemy.exc import OperationalError

_SECRET = "postgresql://user:SENTINEL-SECRET@db/x"
_ID = "demo.deterministic.periodic"
_START = datetime(2026, 10, 4, 12, 0, 0, tzinfo=UTC)
_LOGGER = "app.scheduler.enqueue"


class FakeSession:
    def __enter__(self) -> FakeSession:
        return self

    def __exit__(
        self, et: type[BaseException] | None, e: BaseException | None, tb: TracebackType | None
    ) -> None:
        return None


class Script:
    """Scripted ``enqueue_once`` results; records every call."""

    def __init__(self, *steps: object) -> None:
        self.steps = list(steps)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, session: object) -> Script:
        return self

    def enqueue_once(self, job_type: str, payload: dict[str, object], **kw: Any) -> Any:
        self.calls.append({"job_type": job_type, "payload": payload, **kw})
        step = self.steps.pop(0) if self.steps else EnqueueOnceResult(uuid.uuid4(), True)
        if isinstance(step, BaseException):
            raise step
        return step


def _definition(**kw: object) -> ScheduleDefinition:
    base: dict[str, object] = {
        "id": _ID,
        "job_type": "demo.deterministic",
        "payload": {"scenario": "success"},
        "interval_seconds": 60,
        "max_attempts": 1,
        "misfire_grace_seconds": 30,
    }
    base.update(kw)
    return ScheduleDefinition(**base)  # type: ignore[arg-type]


def _db_error(message: str = _SECRET) -> OperationalError:
    return OperationalError("select 1", {}, Exception(message))


def _run(
    script: Script,
    monkeypatch: pytest.MonkeyPatch,
    *,
    now: datetime | list[datetime] = _START,
    stop: threading.Event | None = None,
    wait: Any = None,
    attempts: int = 5,
    definition: ScheduleDefinition | None = None,
) -> tuple[FireOutcome, list[float]]:
    monkeypatch.setattr(enqueue_module, "JobQueue", script)
    delays: list[float] = []
    ev = stop or threading.Event()
    clock = list(now) if isinstance(now, list) else [now]

    def now_fn() -> datetime:
        return clock.pop(0) if len(clock) > 1 else clock[0]

    def default_wait(delay: float) -> bool:
        delays.append(delay)
        return False

    outcome = fire(
        definition or _definition(),
        session_factory=FakeSession,  # type: ignore[arg-type]
        stop=ev,
        now_fn=now_fn,
        wait=wait if wait is not None else default_wait,
        base_delay_s=1.0,
        cap_delay_s=10.0,
        max_attempts=attempts,
    )
    return outcome, delays


def test_created(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    script = Script(EnqueueOnceResult(uuid.uuid4(), True))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        outcome, _ = _run(script, monkeypatch)
    assert outcome is FireOutcome.ENQUEUED
    assert len(script.calls) == 1
    call = script.calls[0]
    assert call["dedup_key"] == f"{_ID}:20261004T120000Z"
    assert call["max_attempts"] == 1
    assert call["job_type"] == "demo.deterministic"
    assert "run_at" not in call
    msgs = [r.getMessage() for r in caplog.records]
    assert sum("event=job_enqueued" in m for m in msgs) == 1
    assert "outcome=enqueued" in msgs[0]


def test_duplicate(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    script = Script(EnqueueOnceResult(uuid.uuid4(), False))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        outcome, _ = _run(script, monkeypatch)
    assert outcome is FireOutcome.DUPLICATE
    msgs = [r.getMessage() for r in caplog.records]
    assert len(msgs) == 1
    assert "event=job_duplicate_skipped" in msgs[0]
    assert "outcome=duplicate" in msgs[0]


def test_retries_keep_same_key(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(_db_error(), _db_error(), EnqueueOnceResult(uuid.uuid4(), True))
    outcome, delays = _run(script, monkeypatch)
    assert outcome is FireOutcome.ENQUEUED
    assert len(script.calls) == 3
    assert {c["dedup_key"] for c in script.calls} == {f"{_ID}:20261004T120000Z"}
    assert delays == [1.0, 2.0]


@pytest.mark.parametrize("offset", [0.0, 0.4, 29.9])
def test_delayed_callback_within_grace_same_slot(
    monkeypatch: pytest.MonkeyPatch, offset: float
) -> None:
    script = Script()
    outcome, _ = _run(script, monkeypatch, now=_START + timedelta(seconds=offset))
    assert outcome is FireOutcome.ENQUEUED
    assert [c["dedup_key"] for c in script.calls] == [f"{_ID}:20261004T120000Z"]


@pytest.mark.parametrize("offset", [30.1, 59.9])
def test_late_callback_is_missed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, offset: float
) -> None:
    script = Script()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        outcome, _ = _run(script, monkeypatch, now=_START + timedelta(seconds=offset))
    assert outcome is FireOutcome.MISSED
    assert script.calls == []
    msg = caplog.records[0].getMessage()
    assert "event=enqueue_missed" in msg
    assert "outcome=missed" in msg
    assert "lateness_s=" in msg


_KEY_S = f"{_ID}:20261004T120000Z"
_KEY_NEXT = f"{_ID}:20261004T120100Z"
_KEY_PREV = f"{_ID}:20261004T115900Z"


def test_residual_limitation_stalled_callback_is_attributed_to_next_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DOCUMENTED residual limitation: a callback intended for slot S that stalls
    after APScheduler's misfire check until R + I + 1 s is keyed with slot S+1,
    and the genuine S+1 callback is then deduplicated (S+1 legit enqueue lost)."""
    created = EnqueueOnceResult(uuid.uuid4(), True)
    duplicate = EnqueueOnceResult(created.job_id, False)
    script = Script(created, duplicate)
    stalled, _ = _run(script, monkeypatch, now=_START + timedelta(seconds=61))
    genuine, _ = _run(script, monkeypatch, now=_START + timedelta(seconds=60.2))
    assert stalled is FireOutcome.ENQUEUED
    assert genuine is FireOutcome.DUPLICATE
    assert [c["dedup_key"] for c in script.calls] == [_KEY_NEXT, _KEY_NEXT]
    assert _KEY_S not in {c["dedup_key"] for c in script.calls}


@pytest.mark.parametrize("offset", [91.0, 119.9])
def test_stall_beyond_next_slot_grace_is_missed(
    monkeypatch: pytest.MonkeyPatch, offset: float
) -> None:
    script = Script()
    outcome, _ = _run(script, monkeypatch, now=_START + timedelta(seconds=offset))
    assert outcome is FireOutcome.MISSED
    assert script.calls == []


def test_backwards_clock_keys_previous_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    """DOCUMENTED: a wall clock stepped back before the intended run time keys S-1."""
    script = Script()
    outcome, _ = _run(script, monkeypatch, now=_START - timedelta(seconds=1))
    assert outcome is FireOutcome.MISSED  # 59 s after S-1 start exceeds grace 30
    assert script.calls == []
    short = _definition(misfire_grace_seconds=30)
    script = Script()
    outcome, _ = _run(script, monkeypatch, now=_START - timedelta(seconds=31), definition=short)
    assert outcome is FireOutcome.ENQUEUED  # 29 s after S-1 start
    assert [c["dedup_key"] for c in script.calls] == [_KEY_PREV]


def test_retries_after_boundary_never_reread_clock_for_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads: list[datetime] = []
    times = iter([_START + timedelta(seconds=29), _START + timedelta(seconds=75)])

    def now_fn() -> datetime:
        value = next(times)  # a second read would return the next-slot time
        reads.append(value)
        return value

    script = Script(_db_error(), _db_error(), EnqueueOnceResult(uuid.uuid4(), True))
    monkeypatch.setattr(enqueue_module, "JobQueue", script)
    outcome = fire(
        _definition(),
        session_factory=FakeSession,  # type: ignore[arg-type]
        stop=threading.Event(),
        now_fn=now_fn,
        wait=lambda delay: False,
        base_delay_s=1.0,
        cap_delay_s=10.0,
        max_attempts=5,
    )
    assert outcome is FireOutcome.ENQUEUED
    assert len(reads) == 1
    assert [c["dedup_key"] for c in script.calls] == [_KEY_S] * 3


def test_retry_crossing_interval_boundary_keeps_original_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock_reads: list[int] = []
    clock = {"now": _START + timedelta(seconds=0.1)}

    def now_fn() -> datetime:
        clock_reads.append(1)
        return clock["now"]

    def wait(delay: float) -> bool:
        clock["now"] += timedelta(seconds=45)  # crosses 12:01:00 during retries
        return False

    script = Script(_db_error(), _db_error(), _db_error(), EnqueueOnceResult(uuid.uuid4(), True))
    monkeypatch.setattr(enqueue_module, "JobQueue", script)
    outcome = fire(
        _definition(),
        session_factory=FakeSession,  # type: ignore[arg-type]
        stop=threading.Event(),
        now_fn=now_fn,
        wait=wait,
        base_delay_s=1.0,
        cap_delay_s=10.0,
        max_attempts=5,
    )
    assert outcome is FireOutcome.ENQUEUED
    assert clock["now"] > _START + timedelta(seconds=60)
    assert len(clock_reads) == 1
    assert {c["dedup_key"] for c in script.calls} == {f"{_ID}:20261004T120000Z"}
    assert len(script.calls) == 4


def test_exhaustion_and_capped_delays(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    script = Script(*[_db_error() for _ in range(8)])
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        outcome, delays = _run(script, monkeypatch, attempts=6)
    assert outcome is FireOutcome.EXHAUSTED
    assert len(script.calls) == 6
    assert delays == [1.0, 2.0, 4.0, 8.0, 10.0]
    msgs = [r.getMessage() for r in caplog.records]
    assert sum("event=enqueue_db_error" in m for m in msgs) == 6
    gave_up = [m for m in msgs if "event=enqueue_gave_up" in m]
    assert len(gave_up) == 1
    assert "outcome=exhausted" in gave_up[0]
    assert "attempts=6" in gave_up[0]


def test_stop_during_wait(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    script = Script(_db_error(), EnqueueOnceResult(uuid.uuid4(), True))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        outcome, _ = _run(script, monkeypatch, wait=lambda delay: True)
    assert outcome is FireOutcome.STOPPED
    assert len(script.calls) == 1
    assert any("event=enqueue_stopped" in r.getMessage() for r in caplog.records)


def test_stop_already_set_still_runs_first_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    stop = threading.Event()
    stop.set()
    script = Script(EnqueueOnceResult(uuid.uuid4(), True))
    outcome, _ = _run(script, monkeypatch, stop=stop)
    assert outcome is FireOutcome.ENQUEUED
    assert len(script.calls) == 1


def test_stop_set_before_retry_aborts_without_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    stop = threading.Event()
    stop.set()
    script = Script(_db_error())
    outcome, delays = _run(script, monkeypatch, stop=stop)
    assert outcome is FireOutcome.STOPPED
    assert delays == []
    assert len(script.calls) == 1


@pytest.mark.parametrize(
    "exc", [JobTypeError("x"), JobPayloadError("x"), JobDedupKeyError("x"), ValueError("x")]
)
def test_validation_errors_rejected_without_retry(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, exc: Exception
) -> None:
    script = Script(exc)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        outcome, delays = _run(script, monkeypatch)
    assert outcome is FireOutcome.REJECTED
    assert len(script.calls) == 1
    assert delays == []
    assert "event=enqueue_rejected" in caplog.records[0].getMessage()


def test_unexpected_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    script = Script(RuntimeError(_SECRET))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        outcome, delays = _run(script, monkeypatch)
    assert outcome is FireOutcome.ERROR
    assert delays == []
    assert len(script.calls) == 1
    assert "event=enqueue_error" in caplog.records[0].getMessage()
    assert "exc_class=RuntimeError" in caplog.records[0].getMessage()


def test_fire_never_raises_when_clock_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> datetime:
        raise RuntimeError("clock")

    outcome = fire(
        _definition(),
        session_factory=FakeSession,  # type: ignore[arg-type]
        stop=threading.Event(),
        now_fn=boom,
        base_delay_s=1.0,
        cap_delay_s=10.0,
        max_attempts=1,
    )
    assert outcome is FireOutcome.ERROR


def test_logs_never_leak(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    definition = _definition(payload={"scenario": "success", "note": "PAYLOAD-SENTINEL"})
    script = Script(_db_error(), RuntimeError(_SECRET))
    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        _run(script, monkeypatch, definition=definition)
    text = "\n".join(r.getMessage() + str(r.exc_info) for r in caplog.records)
    assert "SENTINEL" not in text
    assert "postgresql://" not in text
    assert "exc_info" not in text or all(r.exc_info is None for r in caplog.records)
    assert all("\n" not in r.getMessage() for r in caplog.records)


def test_log_control_chars_neutralized(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Evil(RuntimeError):
        pass

    Evil.__name__ = "Evil\nevent=injected\x1b" + "A" * 500
    script = Script(Evil("x"))
    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        outcome, _ = _run(script, monkeypatch)
    assert outcome is FireOutcome.ERROR
    msg = caplog.records[0].getMessage()
    assert "\n" not in msg
    assert "\x1b" not in msg
    assert "...[truncated]" in msg
