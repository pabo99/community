"""Unit tests for scheduler structured logging."""

from __future__ import annotations

import logging

import pytest
from app.scheduler.events import ALLOWED_FIELDS, EVENTS, log_event

_LOGGER = logging.getLogger("app.scheduler.test")


def _emit(caplog: pytest.LogCaptureFixture, event: str, **fields: object) -> str:
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="app.scheduler.test"):
        log_event(_LOGGER, event, **fields)
    return caplog.records[-1].getMessage()


def test_allow_list_fields(caplog: pytest.LogCaptureFixture) -> None:
    msg = _emit(
        caplog,
        "job_enqueued",
        schedule_id="s",
        job_type="t",
        slot="20261004T120000Z",
        outcome="enqueued",
        attempt=1,
        delay_s=1.0,
    )
    assert msg == (
        "event=job_enqueued schedule_id=s job_type=t slot=20261004T120000Z "
        "outcome=enqueued attempt=1 delay_s=1.000"
    ) or msg.startswith("event=job_enqueued schedule_id=s job_type=t slot=20261004T120000Z")
    assert "delay_s=1.000" in msg and "attempt=1" in msg
    assert set(ALLOWED_FIELDS) >= {"lateness_s", "attempts", "exc_class"}


def test_unknown_fields_dropped(caplog: pytest.LogCaptureFixture) -> None:
    msg = _emit(caplog, "job_enqueued", payload={"a": 1}, secret="x", schedule_id="s")
    assert "payload" not in msg
    assert "secret" not in msg
    assert "schedule_id=s" in msg


def test_unknown_event_name(caplog: pytest.LogCaptureFixture) -> None:
    assert "event=invalid_event" in _emit(caplog, "nope")
    assert "job_enqueued" in EVENTS


def test_none_values_omitted(caplog: pytest.LogCaptureFixture) -> None:
    assert "job_id" not in _emit(caplog, "job_enqueued", job_id=None)


def test_bounded_and_escaped(caplog: pytest.LogCaptureFixture) -> None:
    msg = _emit(caplog, "enqueue_error", exc_class="A" * 1000)
    assert "...[truncated]" in msg
    assert len(msg) < 400
    msg = _emit(caplog, "enqueue_error", exc_class='x\ny"z\x00\r')
    assert "\n" not in msg
    assert "\r" not in msg
    assert "\x00" not in msg
    assert '\\"' in msg


def test_error_code_sanitized(caplog: pytest.LogCaptureFixture) -> None:
    msg = _emit(caplog, "enqueue_rejected", error_code="bad code\nINJECT")
    assert "\n" not in msg
