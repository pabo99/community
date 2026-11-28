"""Unit tests for shared job definitions and the worker handler registry."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator

import pytest
from app.jobs import definitions
from app.jobs.definitions import (
    JOB_DEFINITIONS,
    JobDefinition,
    definition_job_types,
    register_job_definitions,
)
from app.main import create_app
from app.services.jobs import payloads
from app.worker.handlers import (
    HandlerRegistrationError,
    HandlerRegistry,
    build_handler_registry,
    validate_registry,
)
from fastapi.testclient import TestClient
from pydantic import BaseModel


class _ModelA(BaseModel):
    x: int = 0


class _ModelB(BaseModel):
    y: int = 0


@pytest.fixture
def clean_registry() -> Iterator[None]:
    before = dict(payloads._REGISTRY)
    yield
    payloads._REGISTRY.clear()
    payloads._REGISTRY.update(before)


def test_production_definitions_contain_only_the_demo_job() -> None:
    assert definition_job_types() == frozenset({"demo.deterministic"})
    assert len(JOB_DEFINITIONS) == 1


def test_register_is_idempotent_and_conflict_raises(clean_registry: None) -> None:
    defs = [JobDefinition("test.defs.a", _ModelA), JobDefinition("test.defs.plain")]
    register_job_definitions(defs)
    register_job_definitions(defs)
    assert {"test.defs.a", "test.defs.plain"} <= payloads.registered_types()
    with pytest.raises(ValueError):
        register_job_definitions([JobDefinition("test.defs.a", _ModelB)])


def test_imports_register_nothing() -> None:
    code = (
        "import app.jobs.definitions, app.jobs.demo, app.worker.handlers, app.worker.runner, "
        "app.worker.events, app.worker.signals, app.worker.demo_handler, app.cli.enqueue_demo\n"
        "from app.services.jobs import payloads\n"
        "assert payloads.registered_types() == frozenset(), payloads.registered_types()\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=30, check=False
    )
    assert result.returncode == 0, result.stderr


def test_handler_registry_basics() -> None:
    registry = HandlerRegistry()
    assert registry.get("t") is None

    def handler(_job: object) -> None:  # pragma: no cover - never called
        return None

    registry.register("t", handler)
    assert registry.get("t") is handler
    assert registry.job_types() == frozenset({"t"})
    with pytest.raises(HandlerRegistrationError):
        registry.register("t", handler)


def test_build_handler_registry_has_only_the_demo_handler() -> None:
    assert build_handler_registry().job_types() == frozenset({"demo.deterministic"})


def test_validate_registry() -> None:
    registry = HandlerRegistry()
    registry.register("orphan.type", lambda _job: None)
    with pytest.raises(HandlerRegistrationError, match="orphan.type"):
        validate_registry(registry, [])
    assert validate_registry(registry, [JobDefinition("orphan.type"), JobDefinition("b")]) == ("b",)


def test_lifespan_registers_definitions(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr("app.main.register_job_definitions", lambda: calls.append(1))
    with TestClient(create_app()):
        assert calls == [1]
    assert definitions.definition_job_types() == frozenset({"demo.deterministic"})
