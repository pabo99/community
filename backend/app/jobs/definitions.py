"""Shared job definitions, independent of handler dispatch.

The API and the worker are separate processes. Both call
:func:`register_job_definitions` explicitly at startup so the enqueue allow-list
(``app.services.jobs.payloads``) is populated in each of them. Nothing here
registers at import time, and handlers live separately in ``app.worker`` (the
worker is the only process that needs them).

The production list contains the deterministic demo job (``demo.deterministic``),
always registered. Its types live in ``app.jobs.demo`` (one-directional import).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from pydantic import BaseModel

from app.jobs.demo import DEMO_JOB_TYPE, DemoPayload
from app.services.jobs import payloads


@dataclass(frozen=True)
class JobDefinition:
    """A job type accepted by the queue and its optional payload schema."""

    job_type: str
    payload_model: type[BaseModel] | None = None


JOB_DEFINITIONS: Final[tuple[JobDefinition, ...]] = (JobDefinition(DEMO_JOB_TYPE, DemoPayload),)


def register_job_definitions(definitions: Iterable[JobDefinition] = JOB_DEFINITIONS) -> None:
    """Register every definition with the payload registry (idempotent)."""
    for definition in definitions:
        payloads.register_job_type(definition.job_type, model=definition.payload_model)


def definition_job_types(definitions: Iterable[JobDefinition] = JOB_DEFINITIONS) -> frozenset[str]:
    """Return the job types covered by ``definitions``."""
    return frozenset(d.job_type for d in definitions)
