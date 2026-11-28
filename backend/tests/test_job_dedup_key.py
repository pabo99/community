"""Unit tests for dedup key validation (no database)."""

from __future__ import annotations

import pytest
from app.services.jobs.errors import JobDedupKeyError, JobError
from app.services.jobs.payloads import validate_dedup_key


@pytest.mark.parametrize(
    "key",
    [
        "a",
        "schedule.id:20261004T120000Z",
        "Abc-123_x.y:z",
        "k" * 128,
    ],
)
def test_valid_keys_are_returned_unchanged(key: str) -> None:
    assert validate_dedup_key(key) == key


@pytest.mark.parametrize(
    "key",
    [
        "",
        "k" * 129,
        "has space",
        "line\nbreak",
        "trailing\n",
        "tab\tchar",
        "nul\x00",
        "ctl\x1f",
        "caf\u00e9",
        "\u0661\u0662",
        "slash/not-allowed",
    ],
)
def test_invalid_keys_are_rejected_without_echoing_them(key: str) -> None:
    with pytest.raises(JobDedupKeyError) as exc_info:
        validate_dedup_key(key)
    assert isinstance(exc_info.value, JobError)
    message = str(exc_info.value)
    assert message
    # Fixed text only: never the key (checked for keys long enough to matter).
    if len(key) > 3:
        assert key not in message


@pytest.mark.parametrize("key", [None, 123, b"bytes", ["a"]])
def test_non_string_keys_are_rejected(key: object) -> None:
    with pytest.raises(JobDedupKeyError):
        validate_dedup_key(key)
