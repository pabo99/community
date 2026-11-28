"""Unit tests for schedule definitions, registry and trigger."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta

import pytest
from app.config import Settings
from app.jobs.definitions import register_job_definitions
from app.jobs.demo import DEMO_JOB_TYPE
from app.scheduler.schedules import (
    DEMO_SCHEDULE_ID,
    MAX_INTERVAL_SECONDS,
    MIN_INTERVAL_SECONDS,
    ScheduleConfigError,
    ScheduleDefinition,
    build_schedules,
    build_trigger,
    job_options,
    validate_schedule_definitions,
)
from app.services.jobs import payloads

_URL = "postgresql+psycopg://user:pass@db:5432/community"


def _def(**kwargs: object) -> ScheduleDefinition:
    base: dict[str, object] = {
        "id": "s.one",
        "job_type": DEMO_JOB_TYPE,
        "payload": {"scenario": "success"},
        "interval_seconds": 60,
        "max_attempts": 1,
        "misfire_grace_seconds": 30,
    }
    base.update(kwargs)
    return ScheduleDefinition(**base)  # type: ignore[arg-type]


def _settings(**kwargs: object) -> Settings:
    return Settings(database_url=_URL, **kwargs)  # type: ignore[arg-type]


def test_valid_definition() -> None:
    d = _def()
    assert d.coalesce is True
    assert d.max_instances == 1
    hash(d)


@pytest.mark.parametrize(
    "bad_id", ["", "Upper", "a:b", "-start", ".start", "a" * 65, "sp ace", "a\n"]
)
def test_invalid_id(bad_id: str) -> None:
    with pytest.raises(ScheduleConfigError):
        _def(id=bad_id)


@pytest.mark.parametrize("good_id", ["a", "a" * 64, "x.y_z-1", "0abc"])
def test_valid_id(good_id: str) -> None:
    assert _def(id=good_id).id == good_id


@pytest.mark.parametrize("interval", [9, 0, -1, 86401])
def test_invalid_interval(interval: int) -> None:
    with pytest.raises(ScheduleConfigError):
        _def(interval_seconds=interval, misfire_grace_seconds=5)


@pytest.mark.parametrize("interval", [10, 86400])
def test_interval_bounds(interval: int) -> None:
    assert _def(interval_seconds=interval, misfire_grace_seconds=5).interval_seconds == interval


@pytest.mark.parametrize("grace", [0, -1, 31, 59, 60, 61])
def test_grace_invariant(grace: int) -> None:
    with pytest.raises(ScheduleConfigError):
        _def(misfire_grace_seconds=grace)


@pytest.mark.parametrize(
    ("interval", "max_grace"), [(10, 5), (11, 5), (37, 18), (60, 30), (86400, 43200)]
)
def test_grace_bound_is_half_interval_floor(interval: int, max_grace: int) -> None:
    ok = _def(interval_seconds=interval, misfire_grace_seconds=max_grace)
    assert ok.misfire_grace_seconds == max_grace
    assert _def(interval_seconds=interval, misfire_grace_seconds=1).misfire_grace_seconds == 1
    with pytest.raises(ScheduleConfigError, match="interval_seconds // 2"):
        _def(interval_seconds=interval, misfire_grace_seconds=max_grace + 1)
    with pytest.raises(ScheduleConfigError):
        _def(interval_seconds=interval, misfire_grace_seconds=0)


@pytest.mark.parametrize("interval", [10, 11, 59, 60, 61, 86399, 86400])
def test_demo_definition_valid_for_intervals(interval: int) -> None:
    register_job_definitions()
    (d,) = build_schedules(
        _settings(scheduler_demo_enabled=True, scheduler_demo_interval_seconds=interval)
    )
    assert d.misfire_grace_seconds == max(1, interval // 2)


def test_demo_definition_valid_for_every_allowed_interval() -> None:
    register_job_definitions()
    for interval in range(MIN_INTERVAL_SECONDS, MAX_INTERVAL_SECONDS + 1):
        grace = max(1, interval // 2)
        ScheduleDefinition(
            id=DEMO_SCHEDULE_ID,
            job_type=DEMO_JOB_TYPE,
            payload={"scenario": "success"},
            interval_seconds=interval,
            max_attempts=1,
            misfire_grace_seconds=grace,
        )


@pytest.mark.parametrize("attempts", [0, -1])
def test_invalid_max_attempts(attempts: int) -> None:
    with pytest.raises(ScheduleConfigError):
        _def(max_attempts=attempts)


@pytest.mark.parametrize("instances", [0, 2])
def test_invalid_max_instances(instances: int) -> None:
    with pytest.raises(ScheduleConfigError):
        _def(max_instances=instances)


@pytest.mark.parametrize("job_type", ["", "x" * 129])
def test_invalid_job_type(job_type: str) -> None:
    with pytest.raises(ScheduleConfigError):
        _def(job_type=job_type)


def test_immutable() -> None:
    source = {"scenario": "success"}
    d = _def(payload=source)
    with pytest.raises(FrozenInstanceError):
        d.id = "other"  # type: ignore[misc]
    with pytest.raises(TypeError):
        d.payload["scenario"] = "x"  # type: ignore[index]
    source["scenario"] = "mutated"
    assert d.payload["scenario"] == "success"
    assert replace(d, id="s.two") != d


def test_error_message_never_echoes_payload() -> None:
    with pytest.raises(ScheduleConfigError) as info:
        _def(payload={"scenario": "SECRET-VALUE"}, interval_seconds=1)
    assert "SECRET-VALUE" not in str(info.value)


def test_validate_duplicate_ids() -> None:
    register_job_definitions()
    with pytest.raises(ScheduleConfigError, match="duplicate"):
        validate_schedule_definitions([_def(), _def()])


def test_validate_unregistered_type() -> None:
    register_job_definitions()
    assert not payloads.is_registered("not.registered")
    with pytest.raises(ScheduleConfigError, match="not registered"):
        validate_schedule_definitions([_def(job_type="not.registered")])


def test_validate_invalid_payload() -> None:
    register_job_definitions()
    with pytest.raises(ScheduleConfigError, match="invalid payload") as info:
        validate_schedule_definitions([_def(payload={"scenario": "SECRET-VALUE"})])
    assert "SECRET-VALUE" not in str(info.value)


def test_validate_ok() -> None:
    register_job_definitions()
    validate_schedule_definitions([_def(), _def(id="s.two")])


def test_build_schedules_empty_by_default() -> None:
    assert build_schedules(_settings()) == ()


def test_build_schedules_demo_enabled() -> None:
    register_job_definitions()
    (d,) = build_schedules(_settings(scheduler_demo_enabled=True))
    assert d.id == DEMO_SCHEDULE_ID == "demo.deterministic.periodic"
    assert d.job_type == "demo.deterministic"
    assert dict(d.payload) == {"scenario": "success"}
    assert (d.max_attempts, d.interval_seconds, d.misfire_grace_seconds) == (1, 60, 30)
    assert d.coalesce is True
    assert d.max_instances == 1


def test_build_schedules_interval_from_settings() -> None:
    register_job_definitions()
    (d,) = build_schedules(
        _settings(scheduler_demo_enabled=True, scheduler_demo_interval_seconds=10)
    )
    assert (d.interval_seconds, d.misfire_grace_seconds) == (10, 5)


def _at(h: int, m: int, s: int, micro: int = 0) -> datetime:
    return datetime(2026, 10, 4, h, m, s, micro, tzinfo=UTC)


def test_trigger_epoch_aligned_60() -> None:
    trigger = build_trigger(_def())
    assert trigger.timezone == UTC
    nxt = trigger.get_next_fire_time(None, _at(12, 0, 0, 500000))
    assert nxt == _at(12, 1, 0)
    after = trigger.get_next_fire_time(nxt, nxt)
    assert after is not None
    assert after - nxt == timedelta(seconds=60)


def test_trigger_epoch_aligned_37() -> None:
    d = _def(interval_seconds=37, misfire_grace_seconds=10)
    trigger = build_trigger(d)
    fires = []
    current = trigger.get_next_fire_time(None, _at(12, 0, 0))
    for _ in range(4):
        assert current is not None
        fires.append(current)
        current = trigger.get_next_fire_time(current, current)
    assert all(int(f.timestamp()) % 37 == 0 for f in fires)
    assert all((b - a) == timedelta(seconds=37) for a, b in zip(fires, fires[1:], strict=False))


def test_job_options() -> None:
    assert job_options(_def()) == {
        "id": "s.one",
        "misfire_grace_time": 30,
        "coalesce": True,
        "max_instances": 1,
        "replace_existing": True,
    }
