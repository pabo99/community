"""Deterministic slot identity for scheduled executions (pure, UTC only).

A *slot* is the epoch-aligned UTC grid point
``floor(epoch_seconds / interval) * interval``. Every callback that belongs to
the same interval maps to the same slot, and the dedup key
``<schedule_id>:<YYYYmmddTHHMMSSZ>`` identifies the logical occurrence in the
database. This module imports neither APScheduler nor the database layer.

Slots are derived from a WALL-CLOCK reading (``datetime.now(UTC)``), not a
monotonic clock, and from that reading alone. The functions here cannot know
which slot a callback was *intended* for. If the wall clock jumps backwards
(NTP step, VM restore) a callback intended for slot S may read a time inside
slot S-1 and be keyed S-1. A callback suspended long enough may likewise read a
time inside slot S+1. See "Residual limitation" in ``app.scheduler.enqueue``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Final

EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_ONE_SECOND: Final = timedelta(seconds=1)
_SLOT_FORMAT: Final = "%Y%m%dT%H%M%SZ"


def _to_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None or moment.tzinfo.utcoffset(moment) is None:
        raise ValueError("datetime must be timezone-aware")
    return moment.astimezone(UTC)


def slot_for(interval_seconds: int, now: datetime) -> datetime:
    """Return the start of the slot containing ``now`` as an aware UTC datetime."""
    if interval_seconds < 1:
        raise ValueError("interval_seconds must be >= 1")
    whole_seconds = (_to_utc(now) - EPOCH) // _ONE_SECOND  # integer floor
    return EPOCH + timedelta(seconds=(whole_seconds // interval_seconds) * interval_seconds)


def format_slot(slot: datetime) -> str:
    """Render a slot as ``%Y%m%dT%H%M%SZ`` (UTC)."""
    return _to_utc(slot).strftime(_SLOT_FORMAT)


def dedup_key_for(schedule_id: str, slot: datetime) -> str:
    """Return the deduplication key ``<schedule_id>:<slot>`` (<= 128 chars)."""
    return f"{schedule_id}:{format_slot(slot)}"


def lateness(slot: datetime, now: datetime) -> timedelta:
    """Return how long after the slot start ``now`` is."""
    return _to_utc(now) - _to_utc(slot)
