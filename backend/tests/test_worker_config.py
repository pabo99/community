"""Unit tests for worker settings validation."""

from __future__ import annotations

import socket

import pytest
from app.config import Settings
from pydantic import ValidationError

_URL = "postgresql+psycopg://user:pass@db:5432/community"


def _settings(**kwargs: object) -> Settings:
    return Settings(database_url=_URL, **kwargs)  # type: ignore[arg-type]


def test_defaults() -> None:
    s = _settings()
    assert s.worker_poll_interval_seconds == 2.0
    assert s.worker_recovery_interval_seconds == 60.0
    assert s.worker_db_backoff_base_seconds == 1.0
    assert s.worker_db_backoff_cap_seconds == 30.0
    assert s.worker_log_level == "INFO"
    assert ":" in s.worker_id


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", _URL)
    monkeypatch.setenv("WORKER_ID", "w-1")
    monkeypatch.setenv("WORKER_POLL_INTERVAL_SECONDS", "0.5")
    monkeypatch.setenv("WORKER_LOG_LEVEL", "debug")
    s = Settings()  # type: ignore[call-arg]
    assert s.worker_id == "w-1"
    assert s.worker_poll_interval_seconds == 0.5
    assert s.worker_log_level == "DEBUG"


@pytest.mark.parametrize(
    "field",
    [
        "worker_poll_interval_seconds",
        "worker_recovery_interval_seconds",
        "worker_db_backoff_base_seconds",
        "worker_db_backoff_cap_seconds",
    ],
)
@pytest.mark.parametrize("value", [0, -1])
def test_non_positive_intervals_rejected(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        _settings(**{field: value})


def test_cap_below_base_rejected() -> None:
    with pytest.raises(ValidationError, match="WORKER_DB_BACKOFF_CAP_SECONDS"):
        _settings(worker_db_backoff_base_seconds=5, worker_db_backoff_cap_seconds=1)


def test_invalid_log_level_rejected() -> None:
    with pytest.raises(ValidationError):
        _settings(worker_log_level="LOUD")


def test_worker_id_bounds() -> None:
    assert _settings(worker_id="a" * 128).worker_id == "a" * 128
    with pytest.raises(ValidationError):
        _settings(worker_id="a" * 129)
    with pytest.raises(ValidationError):
        _settings(worker_id="   ")


def test_default_worker_id_is_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "h" * 300)
    s = _settings()
    assert len(s.worker_id) == 128
