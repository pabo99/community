"""Deterministic demonstration job: type, payload schema and error codes.

Pure definitions with no dependency on ``app.jobs.definitions`` or the worker,
so ``definitions`` can import from here without an import cycle. The handler
lives in ``app.worker.demo_handler``.

The demo job has no external side effects. Its outcome depends only on the
persisted attempt number and the validated payload.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

DEMO_JOB_TYPE: Final = "demo.deterministic"

# Controlled error codes (persisted in ``jobs.last_error``).
DEMO_TRANSIENT_FAILURE: Final = "DEMO_TRANSIENT_FAILURE"
# "Persistent" because the scenario always fails; the queue policy still
# retries until ``max_attempts`` is exhausted.
DEMO_PERSISTENT_FAILURE: Final = "DEMO_PERSISTENT_FAILURE"
DEMO_INVALID_PAYLOAD: Final = "DEMO_INVALID_PAYLOAD"

# Fixed error details (never payload data or exception text).
DETAIL_BELOW_THRESHOLD: Final = "attempt below threshold"
DETAIL_ALWAYS_FAILS: Final = "scenario always fails"


class DemoScenario(StrEnum):
    SUCCESS = "success"
    FLAKY = "flaky"
    ALWAYS_FAIL = "always_fail"


class DemoPayload(BaseModel):
    """Payload of ``demo.deterministic`` jobs."""

    model_config = ConfigDict(extra="forbid")

    scenario: DemoScenario
    # Only used by ``flaky``: the first attempt number that succeeds.
    succeed_on_attempt: int = Field(default=2, ge=1, le=10)
