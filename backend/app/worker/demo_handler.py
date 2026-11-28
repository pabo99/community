"""Handler for the deterministic demo job (no I/O, no side effects).

The decision depends only on the persisted attempt number (``job.attempts``,
already incremented by the claim) and the validated payload: no randomness, no
in-memory counters. Running it again with the same input gives the same result,
so it is idempotent. It only raises controlled ``JobExecutionError`` values with
fixed details.
"""

from __future__ import annotations

from pydantic import ValidationError

from app.jobs.demo import (
    DEMO_INVALID_PAYLOAD,
    DEMO_PERSISTENT_FAILURE,
    DEMO_TRANSIENT_FAILURE,
    DETAIL_ALWAYS_FAILS,
    DETAIL_BELOW_THRESHOLD,
    DemoPayload,
    DemoScenario,
)
from app.services.jobs.errors import JobExecutionError
from app.services.jobs.queue import ClaimedJob


def handle_demo(job: ClaimedJob) -> None:
    try:
        payload = DemoPayload.model_validate(job.payload)
    except ValidationError:
        # Never echo Pydantic text: it can contain the offending input.
        raise JobExecutionError(DEMO_INVALID_PAYLOAD, "invalid payload") from None

    if payload.scenario is DemoScenario.SUCCESS:
        return
    if payload.scenario is DemoScenario.FLAKY:
        if job.attempts < payload.succeed_on_attempt:
            raise JobExecutionError(DEMO_TRANSIENT_FAILURE, DETAIL_BELOW_THRESHOLD)
        return
    raise JobExecutionError(DEMO_PERSISTENT_FAILURE, DETAIL_ALWAYS_FAILS)
