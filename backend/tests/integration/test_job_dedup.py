"""Integration tests for idempotent enqueue (``JobQueue.enqueue_once``).

Run against real PostgreSQL. Non-concurrent tests use the rolled-back
``db_session``; concurrency tests live in ``test_job_dedup_concurrency.py``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.models.job import (
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_RETRYING,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    Job,
)
from app.repositories.job import JobRepository
from app.services.jobs import payloads
from app.services.jobs.errors import JobDedupKeyError, JobPayloadError, JobTypeError
from app.services.jobs.queue import EnqueueOnceResult, JobQueue
from sqlalchemy import func, select, text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

pytestmark = pytest.mark.integration

_TYPE = "test.dedup"
_OTHER_TYPE = "test.dedup.other"


@pytest.fixture(autouse=True)
def _register_types() -> None:
    payloads.register_job_type(_TYPE)
    payloads.register_job_type(_OTHER_TYPE)


def _key() -> str:
    return f"test.dedup:{uuid.uuid4().hex}"


def _count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Job)) or 0


def _snapshot(session: Session, job_id: uuid.UUID) -> tuple[object, ...]:
    """All columns of a row, read fresh from the database."""
    row = session.execute(text("SELECT * FROM jobs WHERE id = :id"), {"id": job_id}).one()
    return tuple(row)


def test_first_call_creates_job_with_defaults(db_session: Session) -> None:
    key = _key()
    before = _count(db_session)
    result = JobQueue(db_session).enqueue_once(_TYPE, {"a": 1}, dedup_key=key)
    assert isinstance(result, EnqueueOnceResult)
    assert result.created is True
    job = db_session.get(Job, result.job_id)
    assert job is not None
    db_session.refresh(job)
    assert job.dedup_key == key
    assert job.job_type == _TYPE
    assert job.payload == {"a": 1}
    assert job.status == STATUS_PENDING
    assert job.attempts == 0
    assert job.max_attempts == 5
    assert job.claim_token is None
    assert job.locked_at is None and job.locked_by is None
    assert job.started_at is None and job.finished_at is None
    assert job.last_error is None
    assert job.run_at.tzinfo is not None
    assert job.created_at is not None and job.updated_at is not None
    assert _count(db_session) == before + 1


def test_explicit_run_at_and_max_attempts_are_applied_on_create(db_session: Session) -> None:
    run_at = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)
    result = JobQueue(db_session).enqueue_once(
        _TYPE, dedup_key=_key(), max_attempts=2, run_at=run_at
    )
    job = db_session.get(Job, result.job_id)
    assert job is not None
    db_session.refresh(job)
    assert job.max_attempts == 2
    assert job.run_at == run_at
    assert job.payload == {}


def test_repeat_returns_same_job_and_one_row(db_session: Session) -> None:
    queue = JobQueue(db_session)
    key = _key()
    first = queue.enqueue_once(_TYPE, {}, dedup_key=key)
    second = queue.enqueue_once(_TYPE, {}, dedup_key=key)
    assert first.created is True
    assert second.created is False
    assert second.job_id == first.job_id
    count = db_session.scalar(select(func.count()).select_from(Job).where(Job.dedup_key == key))
    assert count == 1


def test_duplicate_with_different_arguments_leaves_row_unchanged(db_session: Session) -> None:
    queue = JobQueue(db_session)
    key = _key()
    first = queue.enqueue_once(_TYPE, {"v": 1}, dedup_key=key, max_attempts=3)
    before = _snapshot(db_session, first.job_id)
    second = queue.enqueue_once(
        _TYPE,
        {"v": 2},
        dedup_key=key,
        max_attempts=9,
        run_at=datetime.now(UTC) + timedelta(days=1),
    )
    assert second == EnqueueOnceResult(job_id=first.job_id, created=False)
    assert _snapshot(db_session, first.job_id) == before


def test_duplicate_with_different_job_type_is_a_noop(db_session: Session) -> None:
    queue = JobQueue(db_session)
    key = _key()
    first = queue.enqueue_once(_TYPE, {}, dedup_key=key)
    before = _snapshot(db_session, first.job_id)
    second = queue.enqueue_once(_OTHER_TYPE, {}, dedup_key=key)
    assert second == EnqueueOnceResult(job_id=first.job_id, created=False)
    assert _snapshot(db_session, first.job_id) == before
    job = db_session.get(Job, first.job_id)
    assert job is not None and job.job_type == _TYPE


@pytest.mark.parametrize(
    "status", [STATUS_SUCCEEDED, STATUS_FAILED, STATUS_RETRYING, STATUS_RUNNING]
)
def test_duplicate_against_job_in_any_status_is_a_noop(db_session: Session, status: str) -> None:
    queue = JobQueue(db_session)
    key = _key()
    first = queue.enqueue_once(_TYPE, {}, dedup_key=key)
    if status == STATUS_RUNNING:
        db_session.execute(
            text(
                "UPDATE jobs SET status = :s, attempts = 1, claim_token = :t, "
                "locked_at = now(), locked_by = 'w', started_at = now() WHERE id = :id"
            ),
            {"s": status, "t": uuid.uuid4(), "id": first.job_id},
        )
    else:
        db_session.execute(
            text("UPDATE jobs SET status = :s, attempts = 1 WHERE id = :id"),
            {"s": status, "id": first.job_id},
        )
    before = _snapshot(db_session, first.job_id)
    second = queue.enqueue_once(_TYPE, {}, dedup_key=key)
    assert second == EnqueueOnceResult(job_id=first.job_id, created=False)
    assert _snapshot(db_session, first.job_id) == before


def test_duplicate_after_real_claim_and_complete(db_session: Session) -> None:
    queue = JobQueue(db_session)
    key = _key()
    first = queue.enqueue_once(_TYPE, {}, dedup_key=key, run_at=datetime(2000, 1, 1, tzinfo=UTC))
    # Make this job the claimable one regardless of other rows by claiming until found.
    claimed = queue.claim("w")
    assert claimed is not None
    if claimed.id == first.job_id:
        assert queue.complete(claimed.id, claimed.claim_token)
    before = _snapshot(db_session, first.job_id)
    second = queue.enqueue_once(_TYPE, {}, dedup_key=key)
    assert second == EnqueueOnceResult(job_id=first.job_id, created=False)
    assert _snapshot(db_session, first.job_id) == before


def test_distinct_keys_create_distinct_rows(db_session: Session) -> None:
    queue = JobQueue(db_session)
    a = queue.enqueue_once(_TYPE, {}, dedup_key=_key())
    b = queue.enqueue_once(_TYPE, {}, dedup_key=_key())
    assert a.created and b.created
    assert a.job_id != b.job_id


def test_null_keys_coexist_and_enqueue_once_does_not_interfere(db_session: Session) -> None:
    queue = JobQueue(db_session)
    j1 = queue.enqueue(_TYPE, {})
    j2 = queue.enqueue(_TYPE, {})
    assert j1.id != j2.id
    assert j1.dedup_key is None and j2.dedup_key is None
    key = _key()
    once = queue.enqueue_once(_TYPE, {}, dedup_key=key)
    assert once.created is True
    j3 = queue.enqueue(_TYPE, {})
    assert j3.dedup_key is None
    nulls = db_session.scalar(
        select(func.count())
        .select_from(Job)
        .where(Job.id.in_([j1.id, j2.id, j3.id]), Job.dedup_key.is_(None))
    )
    assert nulls == 3


@pytest.mark.parametrize(
    ("kwargs", "job_type", "payload", "error"),
    [
        ({"dedup_key": ""}, _TYPE, {}, JobDedupKeyError),
        ({"dedup_key": "bad key"}, _TYPE, {}, JobDedupKeyError),
        ({"dedup_key": "k" * 129}, _TYPE, {}, JobDedupKeyError),
        ({"dedup_key": "ok-key"}, "unknown.type", {}, JobTypeError),
        ({"dedup_key": "ok-key"}, _TYPE, {"x": "y" * 20000}, JobPayloadError),
        ({"dedup_key": "ok-key", "max_attempts": 0}, _TYPE, {}, ValueError),
    ],
)
def test_invalid_input_raises_and_persists_nothing(
    db_session: Session,
    kwargs: dict[str, object],
    job_type: str,
    payload: dict[str, object],
    error: type[Exception],
) -> None:
    before = _count(db_session)
    with pytest.raises(error):
        JobQueue(db_session).enqueue_once(job_type, payload, **kwargs)  # type: ignore[arg-type]
    assert _count(db_session) == before


def test_other_unique_violation_is_not_swallowed(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The explicit conflict target must not hide a primary key collision."""
    existing = JobQueue(db_session).enqueue(_TYPE, {})
    monkeypatch.setattr("app.repositories.job.uuid.uuid4", lambda: existing.id)
    repo = JobRepository(db_session)
    with pytest.raises(IntegrityError), db_session.begin_nested():
        repo.insert_once(
            job_type=_TYPE,
            payload={},
            dedup_key=_key(),
            max_attempts=1,
            run_at=datetime.now(UTC),
        )


@pytest.mark.parametrize(
    ("bad_key", "error"),
    # 129 characters is stopped by the varchar(128) column itself before the
    # CHECK is evaluated; the empty key is stopped by the CHECK.
    [("", IntegrityError), ("k" * 129, DataError)],
)
def test_db_rejects_bad_dedup_key_lengths(
    db_session: Session, bad_key: str, error: type[Exception]
) -> None:
    with pytest.raises(error), db_session.begin_nested():
        db_session.execute(
            text(
                "INSERT INTO jobs (id, job_type, status, dedup_key) "
                "VALUES (:id, 't', 'pending', :k)"
            ),
            {"id": uuid.uuid4(), "k": bad_key},
        )


def test_unique_constraint_exists_under_exact_name(db_session: Session) -> None:
    rows = db_session.execute(
        text(
            "SELECT conname, contype FROM pg_constraint "
            "WHERE conrelid = 'jobs'::regclass AND conname IN "
            "('uq_jobs_dedup_key', 'ck_jobs_dedup_key_valid')"
        )
    ).all()
    assert {(r[0], r[1]) for r in rows} == {
        ("uq_jobs_dedup_key", "u"),
        ("ck_jobs_dedup_key_valid", "c"),
    }
