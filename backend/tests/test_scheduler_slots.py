"""Unit tests for deterministic slot identity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from app.scheduler.slots import dedup_key_for, format_slot, lateness, slot_for
from app.services.jobs.payloads import validate_dedup_key


def _utc(
    year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0, micro: int = 0
) -> datetime:
    return datetime(year, month, day, hour, minute, second, micro, tzinfo=UTC)


def test_boundaries() -> None:
    assert slot_for(60, _utc(2026, 10, 4, 12, 0, 59, micro=999000)) == _utc(2026, 10, 4, 12, 0, 0)
    assert slot_for(60, _utc(2026, 10, 4, 12, 1, 0)) == _utc(2026, 10, 4, 12, 1, 0)
    assert slot_for(60, _utc(2026, 10, 4, 12, 0, 0)) == _utc(2026, 10, 4, 12, 0, 0)


def test_midnight_and_year_change() -> None:
    assert slot_for(60, _utc(2026, 1, 1, 0, 0, 0)) == _utc(2026, 1, 1)
    assert slot_for(60, _utc(2025, 12, 31, 23, 59, 59, micro=999999)) == _utc(2025, 12, 31, 23, 59)
    assert slot_for(86400, _utc(2025, 12, 31, 23, 59, 59)) == _utc(2025, 12, 31)


def test_non_day_dividing_intervals() -> None:
    # 90 s and 37 s grids are epoch-aligned, not day-aligned.
    for interval in (90, 37):
        now = _utc(2026, 10, 4, 12, 0, 30)
        slot = slot_for(interval, now)
        epoch_s = int(slot.timestamp())
        assert epoch_s % interval == 0
        assert timedelta(0) <= now - slot < timedelta(seconds=interval)
        assert slot_for(interval, slot) == slot
        assert slot_for(interval, slot - timedelta(microseconds=1)) == slot - timedelta(
            seconds=interval
        )


def test_aware_non_utc_converted() -> None:
    tz = timezone(timedelta(hours=-5))
    local = datetime(2026, 10, 4, 7, 0, 30, tzinfo=tz)
    assert slot_for(60, local) == _utc(2026, 10, 4, 12, 0, 0)
    assert slot_for(60, local).tzinfo is UTC


def test_naive_rejected() -> None:
    with pytest.raises(ValueError):
        slot_for(60, datetime(2026, 10, 4, 12, 0, 0))
    with pytest.raises(ValueError):
        lateness(_utc(2026, 1, 1), datetime(2026, 1, 1))


def test_invalid_interval() -> None:
    with pytest.raises(ValueError):
        slot_for(0, _utc(2026, 1, 1))


def test_format_and_key() -> None:
    slot = _utc(2026, 10, 4, 12, 0, 0)
    assert format_slot(slot) == "20261004T120000Z"
    assert dedup_key_for("demo.deterministic.periodic", slot) == (
        "demo.deterministic.periodic:20261004T120000Z"
    )


def test_key_bound_and_accepted() -> None:
    sid = "a" * 64
    key = dedup_key_for(sid, _utc(2026, 10, 4, 12, 0, 0))
    assert len(key) <= 128
    assert validate_dedup_key(key) == key


def test_determinism() -> None:
    now = _utc(2026, 10, 4, 12, 0, 17, micro=5)
    assert slot_for(60, now) == slot_for(60, now)
    assert dedup_key_for("x", slot_for(60, now)) == dedup_key_for("x", slot_for(60, now))


def test_lateness() -> None:
    slot = _utc(2026, 10, 4, 12, 0, 0)
    assert lateness(slot, _utc(2026, 10, 4, 12, 0, 5, micro=500000)) == timedelta(seconds=5.5)
    assert lateness(slot, slot) == timedelta(0)
