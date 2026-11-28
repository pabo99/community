"""Concurrency tests for ``enqueue_once`` over independent PostgreSQL sessions.

Determinism without sleeps: threads are released together by a ``Barrier``;
blocking is observed by polling ``pg_stat_activity`` (bounded by a deadline)
rather than by fixed delays. Every connection has bounded lock/statement
timeouts so a hang becomes a failure.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from app.models.job import Job
from app.repositories.job import JobRepository
from app.services.jobs import payloads
from app.services.jobs.queue import EnqueueOnceResult, JobQueue
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.orm import Session

pytestmark = pytest.mark.integration

_TYPE = "test.dedup.concurrency"
_LOCK_TIMEOUT_MS = 10000
_STATEMENT_TIMEOUT_MS = 15000
_POLL_DEADLINE_S = 10.0


@pytest.fixture(autouse=True)
def _register_type() -> None:
    payloads.register_job_type(_TYPE)


def _bounded_session(engine: Engine) -> Session:
    connection = engine.connect()
    connection.execute(text(f"SET lock_timeout = {_LOCK_TIMEOUT_MS}"))
    connection.execute(text(f"SET statement_timeout = {_STATEMENT_TIMEOUT_MS}"))
    connection.commit()
    return Session(bind=connection, expire_on_commit=False)


@pytest.fixture
def keys(migrated_engine: Engine) -> Iterator[list[str]]:
    """Keys used by a test; their committed rows are deleted afterwards."""
    used: list[str] = []
    yield used
    with Session(migrated_engine) as cleaner:
        cleaner.execute(delete(Job).where(Job.dedup_key.in_(used)))
        cleaner.commit()


def _new_key(keys: list[str]) -> str:
    key = f"test.dedup.concurrency:{uuid.uuid4().hex}"
    keys.append(key)
    return key


def _rows(engine: Engine, key: str) -> list[uuid.UUID]:
    with Session(engine) as s:
        return list(s.scalars(select(Job.id).where(Job.dedup_key == key)))


def _wait_until_blocked(engine: Engine, pid: int) -> None:
    """Poll (bounded) until backend ``pid`` waits on a lock."""
    deadline = time.monotonic() + _POLL_DEADLINE_S
    release = threading.Event()
    with engine.connect() as monitor:
        while time.monotonic() < deadline:
            wait = monitor.execute(
                text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :p"),
                {"p": pid},
            ).scalar_one_or_none()
            monitor.rollback()
            if wait == "Lock":
                return
            release.wait(0.02)  # bounded poll interval, not an ordering assumption
    pytest.fail("second session never blocked on the uncommitted dedup key")


def test_same_key_from_many_sessions_creates_exactly_one(
    migrated_engine: Engine, keys: list[str]
) -> None:
    key = _new_key(keys)
    n = 8
    barrier = threading.Barrier(n, timeout=10)
    results: list[EnqueueOnceResult] = []
    errors: list[BaseException] = []
    guard = threading.Lock()

    def worker() -> None:
        session = _bounded_session(migrated_engine)
        try:
            barrier.wait()
            result = JobQueue(session).enqueue_once(_TYPE, {}, dedup_key=key)
            with guard:
                results.append(result)
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
            with guard:
                errors.append(exc)
        finally:
            session.close()

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors
    assert len(results) == n
    assert sum(r.created for r in results) == 1
    assert len({r.job_id for r in results}) == 1
    assert _rows(migrated_engine, key) == [results[0].job_id]


def test_different_keys_concurrently_all_created(migrated_engine: Engine, keys: list[str]) -> None:
    n = 8
    all_keys = [_new_key(keys) for _ in range(n)]
    barrier = threading.Barrier(n, timeout=10)
    results: list[EnqueueOnceResult] = []
    errors: list[BaseException] = []
    guard = threading.Lock()

    def worker(key: str) -> None:
        session = _bounded_session(migrated_engine)
        try:
            barrier.wait()
            result = JobQueue(session).enqueue_once(_TYPE, {}, dedup_key=key)
            with guard:
                results.append(result)
        except BaseException as exc:  # noqa: BLE001
            with guard:
                errors.append(exc)
        finally:
            session.close()

    threads = [threading.Thread(target=worker, args=(k,)) for k in all_keys]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors
    assert len(results) == n and all(r.created for r in results)
    assert len({r.job_id for r in results}) == n


def _run_blocked_second_session(
    engine: Engine, key: str, finish_a: str
) -> tuple[EnqueueOnceResult, uuid.UUID | None]:
    """A inserts ``key`` uncommitted; B enqueue_once blocks; then A commits/rolls back."""
    session_a = _bounded_session(engine)
    a_id: uuid.UUID | None = None
    try:
        a_id = JobRepository(session_a).insert_once(
            job_type=_TYPE,
            payload={},
            dedup_key=key,
            max_attempts=5,
            run_at=datetime.now(UTC),
        )
        assert a_id is not None  # A holds the uncommitted key

        box: dict[str, object] = {}
        pid_ready = threading.Event()

        def run_b() -> None:
            session_b = _bounded_session(engine)
            try:
                box["pid"] = (
                    session_b.connection().exec_driver_sql("SELECT pg_backend_pid()").scalar()
                )
                pid_ready.set()
                box["result"] = JobQueue(session_b).enqueue_once(_TYPE, {}, dedup_key=key)
            except BaseException as exc:  # noqa: BLE001
                box["error"] = exc
            finally:
                pid_ready.set()
                session_b.close()

        thread = threading.Thread(target=run_b)
        thread.start()
        assert pid_ready.wait(10)
        assert "error" not in box
        _wait_until_blocked(engine, int(box["pid"]))  # type: ignore[call-overload]
        assert "result" not in box  # B is still waiting on A
        if finish_a == "commit":
            session_a.commit()
        else:
            session_a.rollback()
        thread.join(timeout=30)
        assert not thread.is_alive()
        assert "error" not in box, box.get("error")
        result = box["result"]
        assert isinstance(result, EnqueueOnceResult)
        return result, a_id
    finally:
        session_a.close()


def test_second_session_blocks_until_first_commits_then_sees_duplicate(
    migrated_engine: Engine, keys: list[str]
) -> None:
    key = _new_key(keys)
    result, a_id = _run_blocked_second_session(migrated_engine, key, "commit")
    assert result.created is False
    assert result.job_id == a_id
    assert _rows(migrated_engine, key) == [a_id]


def test_second_session_creates_after_first_rolls_back(
    migrated_engine: Engine, keys: list[str]
) -> None:
    key = _new_key(keys)
    result, a_id = _run_blocked_second_session(migrated_engine, key, "rollback")
    assert result.created is True
    assert result.job_id != a_id
    assert _rows(migrated_engine, key) == [result.job_id]
    with Session(migrated_engine) as s:
        assert s.scalar(select(func.count()).select_from(Job).where(Job.id == a_id)) == 0
