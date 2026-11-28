"""Unit tests for the deterministic demo job (no database)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from app.jobs.definitions import definition_job_types, register_job_definitions
from app.jobs.demo import (
    DEMO_INVALID_PAYLOAD,
    DEMO_JOB_TYPE,
    DEMO_PERSISTENT_FAILURE,
    DEMO_TRANSIENT_FAILURE,
    DemoPayload,
)
from app.main import create_app
from app.services.jobs import payloads
from app.services.jobs.errors import JobExecutionError
from app.services.jobs.queue import ClaimedJob
from app.worker.demo_handler import handle_demo
from app.worker.handlers import build_handler_registry, validate_registry
from fastapi.testclient import TestClient
from pydantic import ValidationError

_SENTINEL = "payload-secret-sentinel"


@pytest.fixture
def clean_registry() -> Iterator[None]:
    before = dict(payloads._REGISTRY)
    yield
    payloads._REGISTRY.clear()
    payloads._REGISTRY.update(before)


def _job(payload: dict[str, object], attempts: int, max_attempts: int = 3) -> ClaimedJob:
    return ClaimedJob(
        id=uuid.uuid4(),
        job_type=DEMO_JOB_TYPE,
        payload=payload,
        attempts=attempts,
        max_attempts=max_attempts,
        claim_token=uuid.uuid4(),
    )


@pytest.mark.parametrize(
    "data",
    [
        {"scenario": "nope"},
        {},
        {"scenario": "success", "extra": 1},
        {"scenario": "flaky", "succeed_on_attempt": 0},
        {"scenario": "flaky", "succeed_on_attempt": 11},
    ],
)
def test_payload_rejects_invalid(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        DemoPayload.model_validate(data)


def test_payload_defaults() -> None:
    assert DemoPayload.model_validate({"scenario": "flaky"}).succeed_on_attempt == 2


def test_success_scenario() -> None:
    handle_demo(_job({"scenario": "success"}, attempts=1))


def test_flaky_scenario_depends_on_persisted_attempts() -> None:
    payload: dict[str, object] = {"scenario": "flaky", "succeed_on_attempt": 2}
    with pytest.raises(JobExecutionError) as info:
        handle_demo(_job(payload, attempts=1))
    assert info.value.code == DEMO_TRANSIENT_FAILURE
    assert info.value.detail == "attempt below threshold"
    handle_demo(_job(payload, attempts=2))
    handle_demo(_job(payload, attempts=3))


@pytest.mark.parametrize("attempts", [1, 2, 3])
def test_always_fail_scenario(attempts: int) -> None:
    with pytest.raises(JobExecutionError) as info:
        handle_demo(_job({"scenario": "always_fail"}, attempts=attempts))
    assert info.value.code == DEMO_PERSISTENT_FAILURE
    assert info.value.detail == "scenario always fails"


def test_invalid_payload_is_controlled_and_does_not_echo_input() -> None:
    with pytest.raises(JobExecutionError) as info:
        handle_demo(_job({"scenario": _SENTINEL}, attempts=1))
    assert info.value.code == DEMO_INVALID_PAYLOAD
    assert _SENTINEL not in f"{info.value.code} {info.value.detail} {info.value!s}"
    assert info.value.__cause__ is None


def test_handler_is_repeatable_with_same_input() -> None:
    job = _job({"scenario": "flaky", "succeed_on_attempt": 2}, attempts=1)
    outcomes = []
    for _ in range(2):
        with pytest.raises(JobExecutionError) as info:
            handle_demo(job)
        outcomes.append((info.value.code, info.value.detail))
    assert outcomes[0] == outcomes[1]


def test_production_registry_validates_and_has_no_handlerless_definitions() -> None:
    registry = build_handler_registry()
    assert validate_registry(registry) == ()
    assert registry.job_types() == definition_job_types() == frozenset({DEMO_JOB_TYPE})


def test_shared_registration_validates_demo_payloads(clean_registry: None) -> None:
    payloads._REGISTRY.pop(DEMO_JOB_TYPE, None)
    assert not payloads.is_registered(DEMO_JOB_TYPE)
    register_job_definitions()
    assert payloads.is_registered(DEMO_JOB_TYPE)
    assert payloads.validate_payload(DEMO_JOB_TYPE, {"scenario": "flaky"}) == {
        "scenario": "flaky",
        "succeed_on_attempt": 2,
    }
    with pytest.raises(Exception):  # noqa: B017, PT011 - JobPayloadError
        payloads.validate_payload(DEMO_JOB_TYPE, {"scenario": "bad"})


def test_api_app_registers_demo_type_via_shared_contract(clean_registry: None) -> None:
    payloads._REGISTRY.pop(DEMO_JOB_TYPE, None)
    with TestClient(create_app()):
        assert payloads.is_registered(DEMO_JOB_TYPE)
