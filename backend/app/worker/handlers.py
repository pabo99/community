"""Explicit handler registry for the worker (handler dispatch only).

Registering a handler here does NOT register the payload type for enqueueing;
that is the job of ``app.jobs.definitions``. The production registry is empty
until M1-11d.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from app.jobs.definitions import JOB_DEFINITIONS, JobDefinition, definition_job_types
from app.services.jobs.queue import ClaimedJob

JobHandler = Callable[[ClaimedJob], None]


class HandlerRegistrationError(Exception):
    """Invalid handler registration or registry/definition mismatch."""


class HandlerRegistry:
    """Maps job types to handlers. Stores only; no side effects elsewhere."""

    def __init__(self) -> None:
        self._handlers: dict[str, JobHandler] = {}

    def register(self, job_type: str, handler: JobHandler) -> None:
        if job_type in self._handlers:
            raise HandlerRegistrationError(f"handler already registered for '{job_type}'")
        self._handlers[job_type] = handler

    def get(self, job_type: str) -> JobHandler | None:
        return self._handlers.get(job_type)

    def job_types(self) -> frozenset[str]:
        return frozenset(self._handlers)


def build_handler_registry() -> HandlerRegistry:
    """Build the production registry (empty until M1-11d)."""
    return HandlerRegistry()


def validate_registry(
    registry: HandlerRegistry, definitions: Iterable[JobDefinition] = JOB_DEFINITIONS
) -> tuple[str, ...]:
    """Fail fast if a handler has no definition; return definitions without handler."""
    defined = definition_job_types(definitions)
    orphans = sorted(registry.job_types() - defined)
    if orphans:
        raise HandlerRegistrationError(
            "handlers registered without a job definition: " + ", ".join(orphans)
        )
    return tuple(sorted(defined - registry.job_types()))
