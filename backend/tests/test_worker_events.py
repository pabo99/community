"""Unit tests for secret-safe worker event logging."""

from __future__ import annotations

import logging
import uuid
from enum import StrEnum

import pytest
from app.worker.events import MAX_VALUE_LENGTH, encode_value, log_event

_LOGGER = logging.getLogger("test.worker.events")


def _emit(caplog: pytest.LogCaptureFixture, event: str, **fields: object) -> str:
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger=_LOGGER.name):
        log_event(_LOGGER, event, **fields)
    return caplog.records[-1].getMessage()


def test_only_allowed_fields_emitted(caplog: pytest.LogCaptureFixture) -> None:
    msg = _emit(
        caplog, "job_claimed", job_id="j1", claim_token="secret-token", payload="p", message="m"
    )
    assert msg == "event=job_claimed job_id=j1"
    assert "secret-token" not in msg


def test_field_order_is_deterministic(caplog: pytest.LogCaptureFixture) -> None:
    msg = _emit(caplog, "job_failed", exc_class="X", attempt=2, worker_id="w")
    assert msg == "event=job_failed worker_id=w attempt=2 exc_class=X"


def test_unknown_event(caplog: pytest.LogCaptureFixture) -> None:
    assert _emit(caplog, "nope").startswith("event=invalid_event")


def test_value_is_bounded() -> None:
    encoded = encode_value("x" * 5000)
    assert len(encoded) <= MAX_VALUE_LENGTH + len("...[truncated]") + 2
    assert "truncated" in encoded


@pytest.mark.parametrize("bad", ["a\nb", "a\rb", "a\x00b", "a\x1b[31mb", "a\u2028b", "a\x7fb"])
def test_control_characters_neutralized(bad: str, caplog: pytest.LogCaptureFixture) -> None:
    msg = _emit(caplog, "job_failed", job_type=bad)
    assert "\n" not in msg and "\r" not in msg
    assert all(ord(c) >= 0x20 and c != "\x7f" and c not in "\u2028\u2029" for c in msg)


def test_value_cannot_forge_fields(caplog: pytest.LogCaptureFixture) -> None:
    msg = _emit(caplog, "job_failed", job_type='evil value" other=1')
    assert msg == 'event=job_failed job_type="evil value\\" other=1"'
    assert " other=1" not in msg.replace('\\" other=1', "")


class _Color(StrEnum):
    RED = "red"


class _Unprintable:
    def __str__(self) -> str:
        raise RuntimeError("boom")


def test_coercion() -> None:
    uid = uuid.UUID(int=1)
    assert encode_value(uid) == str(uid)
    assert encode_value(3) == "3"
    assert encode_value(1.23456) == "1.235"
    assert encode_value(True) == "true"
    assert encode_value(_Color.RED) == "red"
    assert encode_value(_Unprintable()) == '"<unprintable>"'


def test_none_field_omitted(caplog: pytest.LogCaptureFixture) -> None:
    assert _emit(caplog, "db_error", exc_class=None) == "event=db_error"


def test_error_code_is_sanitized(caplog: pytest.LogCaptureFixture) -> None:
    msg = _emit(caplog, "job_failed", error_code="bad code\nx")
    assert msg == "event=job_failed error_code=BADCODEX"
