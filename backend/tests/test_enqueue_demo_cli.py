"""Unit tests for ``python -m app.cli.enqueue_demo`` (no live database)."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from app.cli import enqueue_demo as cli
from app.jobs.demo import DEMO_JOB_TYPE
from app.services.jobs import payloads
from sqlalchemy.exc import OperationalError

_PASSWORD = "dummy-secret-pw"
_URL = f"postgresql+psycopg://user:{_PASSWORD}@localhost:5432/community_unit"


@pytest.fixture
def clean_registry() -> Iterator[None]:
    before = dict(payloads._REGISTRY)
    yield
    payloads._REGISTRY.clear()
    payloads._REGISTRY.update(before)


class _FakeJob:
    def __init__(self, max_attempts: int) -> None:
        self.id = uuid.uuid4()
        self.job_type = DEMO_JOB_TYPE
        self.status = "pending"
        self.max_attempts = max_attempts


class _FakeSession:
    """Session stand-in; JobQueue is patched so only enqueue arguments matter."""

    def __enter__(self) -> _FakeSession:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def _factory() -> Any:
    return _FakeSession()


def _patch_queue(monkeypatch: pytest.MonkeyPatch, calls: list[dict[str, Any]]) -> None:
    class FakeQueue:
        def __init__(self, session: object) -> None:
            pass

        def enqueue(self, job_type: str, payload: Any, **kwargs: Any) -> _FakeJob:
            calls.append({"job_type": job_type, "payload": payload, **kwargs})
            return _FakeJob(kwargs["max_attempts"])

    monkeypatch.setattr(cli, "JobQueue", FakeQueue)


def test_invalid_scenario_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        cli.main(["--scenario", "bogus"], session_factory=_factory)
    assert info.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_scenario_is_required() -> None:
    with pytest.raises(SystemExit) as info:
        cli.main([], session_factory=_factory)
    assert info.value.code == 2


@pytest.mark.parametrize(
    "flags",
    [
        ["--succeed-on-attempt", "0"],
        ["--succeed-on-attempt", "11"],
        ["--max-attempts", "0"],
        ["--max-attempts", "11"],
        ["--max-attempts", "abc"],
    ],
)
def test_limits_exit_2(flags: list[str]) -> None:
    with pytest.raises(SystemExit) as info:
        cli.main(["--scenario", "flaky", *flags], session_factory=_factory)
    assert info.value.code == 2


@pytest.mark.parametrize("delay", ["nan", "inf", "-inf", "-1", "-0.5", "3600.01", "abc"])
def test_delay_must_be_finite_non_negative_and_bounded(delay: str) -> None:
    with pytest.raises(SystemExit) as info:
        cli.main(["--scenario", "success", f"--delay-seconds={delay}"], session_factory=_factory)
    assert info.value.code == 2


@pytest.mark.parametrize("delay", ["0", "3600", "1.5"])
def test_valid_delay_boundaries(monkeypatch: pytest.MonkeyPatch, delay: str) -> None:
    calls: list[dict[str, Any]] = []
    _patch_queue(monkeypatch, calls)
    assert (
        cli.main(["--scenario", "success", f"--delay-seconds={delay}"], session_factory=_factory)
        == 0
    )
    assert len(calls) == 1


def test_valid_output_has_only_expected_fields(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", _URL)
    calls: list[dict[str, Any]] = []
    _patch_queue(monkeypatch, calls)
    code = cli.main(
        ["--scenario", "flaky", "--max-attempts", "4", "--succeed-on-attempt", "3"],
        session_factory=_factory,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    line = captured.out.strip()
    assert "\n" not in line
    assert re.fullmatch(
        r"job_id=[0-9a-f-]{36} job_type=demo\.deterministic status=pending max_attempts=4", line
    )
    for forbidden in (_PASSWORD, _URL, "DATABASE_URL", "postgresql"):
        assert forbidden not in captured.out + captured.err
    assert calls[0]["payload"] == {"scenario": "flaky", "succeed_on_attempt": 3}
    assert calls[0]["max_attempts"] == 4


@pytest.mark.parametrize(
    ("scenario", "expected"), [("success", 1), ("flaky", 3), ("always_fail", 3)]
)
def test_default_max_attempts(
    monkeypatch: pytest.MonkeyPatch, scenario: str, expected: int
) -> None:
    calls: list[dict[str, Any]] = []
    _patch_queue(monkeypatch, calls)
    assert cli.main(["--scenario", scenario], session_factory=_factory) == 0
    assert calls[0]["max_attempts"] == expected


def test_database_failure_exits_1_with_fixed_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Failing:
        def __init__(self, session: object) -> None:
            pass

        def enqueue(self, *args: object, **kwargs: object) -> None:
            raise OperationalError("SELECT", {}, Exception(f"connect {_URL}"))

    monkeypatch.setattr(cli, "JobQueue", Failing)
    assert cli.main(["--scenario", "success"], session_factory=_factory) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == "Database error: could not enqueue demo job"
    assert _PASSWORD not in captured.err


def test_registration_goes_through_shared_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    monkeypatch.setattr(cli, "register_job_definitions", lambda: order.append("register"))

    class Queue:
        def __init__(self, session: object) -> None:
            pass

        def enqueue(self, *args: object, **kwargs: Any) -> _FakeJob:
            order.append("enqueue")
            return _FakeJob(kwargs["max_attempts"])

    monkeypatch.setattr(cli, "JobQueue", Queue)
    assert cli.main(["--scenario", "success"], session_factory=_factory) == 0
    assert order == ["register", "enqueue"]


def test_enqueue_rejected_when_registration_is_skipped(
    monkeypatch: pytest.MonkeyPatch, clean_registry: None, capsys: pytest.CaptureFixture[str]
) -> None:
    payloads._REGISTRY.pop(DEMO_JOB_TYPE, None)
    monkeypatch.setattr(cli, "register_job_definitions", lambda: None)
    assert cli.main(["--scenario", "success"], session_factory=_factory) == 2
    assert "rejected" in capsys.readouterr().err
