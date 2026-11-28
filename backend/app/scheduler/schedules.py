"""Code-defined schedule registry (UTC only, nothing registered at import).

Schedules are explicit :class:`ScheduleDefinition` values built by
:func:`build_schedules`. The registry is empty unless the demo schedule is
enabled (``SCHEDULER_DEMO_ENABLED``, default false). No business jobs exist.

Callers must run ``register_job_definitions()`` before
:func:`validate_schedule_definitions`; this module never registers job types.

Trigger model: :func:`build_trigger` returns an ``IntervalTrigger`` anchored at
the Unix epoch in UTC, so fire times lie on the same epoch-aligned grid used by
``app.scheduler.slots``. No scheduler is created or started here; the runner
(M1-12c) passes :func:`job_options` to ``add_job``.

``max_instances`` must be 1: overlapping callbacks of one schedule would only
compete for the same dedup key, and a longer callback than its interval is
already handled by the retry bound and the lateness guard.

Misfire grace bound: ``1 <= misfire_grace_seconds <= interval_seconds // 2``.
The tighter bound (previously ``< interval``) raises the minimum stall that can
shift a callback into the next slot to at least ``interval / 2`` (5 s for the
10 s minimum interval, 30 s for 60 s). It does NOT remove that window: see
"Residual limitation" in ``app.scheduler.enqueue``. APScheduler 3.x only
guarantees the misfire check against the intended run time when the executor
starts the job; the callable receives no scheduled time.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from apscheduler.triggers.interval import IntervalTrigger

from app.jobs.demo import DEMO_JOB_TYPE
from app.scheduler.slots import EPOCH
from app.services.jobs import payloads
from app.services.jobs.errors import JobError

if TYPE_CHECKING:
    from app.config import Settings

_ID_RE: Final = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
MIN_INTERVAL_SECONDS: Final = 10
MAX_INTERVAL_SECONDS: Final = 86400
_MAX_JOB_TYPE_LENGTH: Final = 128

DEMO_SCHEDULE_ID: Final = "demo.deterministic.periodic"


class ScheduleConfigError(Exception):
    """A schedule definition is invalid. Messages never echo payload values."""


@dataclass(frozen=True)
class ScheduleDefinition:
    id: str
    job_type: str
    payload: Mapping[str, object] = field(compare=False, hash=False)
    interval_seconds: int
    max_attempts: int
    misfire_grace_seconds: int
    coalesce: bool = True
    max_instances: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or _ID_RE.fullmatch(self.id) is None:
            raise ScheduleConfigError(
                "schedule id must match ^[a-z0-9][a-z0-9._-]{0,63}$ (lowercase, no ':')"
            )
        sid = self.id
        if (
            not isinstance(self.job_type, str)
            or not self.job_type
            or len(self.job_type) > _MAX_JOB_TYPE_LENGTH
        ):
            raise ScheduleConfigError(f"schedule '{sid}': job_type must be 1 to 128 characters")
        if (
            isinstance(self.interval_seconds, bool)
            or not isinstance(self.interval_seconds, int)
            or not MIN_INTERVAL_SECONDS <= self.interval_seconds <= MAX_INTERVAL_SECONDS
        ):
            raise ScheduleConfigError(
                f"schedule '{sid}': interval_seconds must be between "
                f"{MIN_INTERVAL_SECONDS} and {MAX_INTERVAL_SECONDS}"
            )
        if (
            isinstance(self.misfire_grace_seconds, bool)
            or not isinstance(self.misfire_grace_seconds, int)
            or not 1 <= self.misfire_grace_seconds <= self.interval_seconds // 2
        ):
            raise ScheduleConfigError(
                f"schedule '{sid}': misfire_grace_seconds must be >= 1 and <= interval_seconds // 2"
            )
        if (
            isinstance(self.max_attempts, bool)
            or not isinstance(self.max_attempts, int)
            or self.max_attempts < 1
        ):
            raise ScheduleConfigError(f"schedule '{sid}': max_attempts must be >= 1")
        if self.max_instances != 1:
            raise ScheduleConfigError(f"schedule '{sid}': max_instances must be 1")
        if not isinstance(self.coalesce, bool):
            raise ScheduleConfigError(f"schedule '{sid}': coalesce must be a boolean")
        if not isinstance(self.payload, Mapping):
            raise ScheduleConfigError(f"schedule '{sid}': payload must be a mapping")
        object.__setattr__(self, "payload", MappingProxyType(dict(self.payload)))


def validate_schedule_definitions(definitions: Iterable[ScheduleDefinition]) -> None:
    """Check unique ids, registered job types and valid payloads."""
    seen: set[str] = set()
    for definition in definitions:
        if definition.id in seen:
            raise ScheduleConfigError(f"duplicate schedule id '{definition.id}'")
        seen.add(definition.id)
        if not payloads.is_registered(definition.job_type):
            raise ScheduleConfigError(
                f"schedule '{definition.id}': job type is not registered "
                "(call register_job_definitions() first)"
            )
        try:
            payloads.validate_payload(definition.job_type, dict(definition.payload))
        except JobError as exc:
            raise ScheduleConfigError(f"schedule '{definition.id}': invalid payload") from exc


def build_schedules(settings: Settings) -> tuple[ScheduleDefinition, ...]:
    """Return the enabled schedules (empty unless the demo schedule is enabled)."""
    if not settings.scheduler_demo_enabled:
        return ()
    interval = settings.scheduler_demo_interval_seconds
    definitions = (
        ScheduleDefinition(
            id=DEMO_SCHEDULE_ID,
            job_type=DEMO_JOB_TYPE,
            payload={"scenario": "success"},
            interval_seconds=interval,
            max_attempts=1,
            misfire_grace_seconds=max(1, interval // 2),
            coalesce=True,
            max_instances=1,
        ),
    )
    validate_schedule_definitions(definitions)
    return definitions


def build_trigger(definition: ScheduleDefinition) -> IntervalTrigger:
    """Epoch-anchored UTC interval trigger (fire times on the slot grid)."""
    return IntervalTrigger(seconds=definition.interval_seconds, start_date=EPOCH, timezone=UTC)


def job_options(definition: ScheduleDefinition) -> dict[str, object]:
    """Keyword options for APScheduler's ``add_job`` (M1-12c)."""
    return {
        "id": definition.id,
        "misfire_grace_time": definition.misfire_grace_seconds,
        "coalesce": definition.coalesce,
        "max_instances": definition.max_instances,
        "replace_existing": True,
    }
