"""Unit tests for scheduler settings validation."""

from __future__ import annotations

import pytest
from app.config import Settings
from pydantic import ValidationError

_URL = "postgresql+psycopg://user:pass@db:5432/community"


def _settings(**kwargs: object) -> Settings:
    return Settings(database_url=_URL, **kwargs)  # type: ignore[arg-type]


def test_defaults() -> None:
    s = _settings()
    assert s.scheduler_demo_enabled is False
    assert s.scheduler_demo_interval_seconds == 60
    assert s.scheduler_shutdown_timeout_seconds == 10.0
    assert s.scheduler_enqueue_max_attempts == 5
    assert s.scheduler_db_retry_base_seconds == 1.0
    assert s.scheduler_db_retry_cap_seconds == 10.0
    assert s.scheduler_log_level == "INFO"


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", _URL)
    monkeypatch.setenv("SCHEDULER_DEMO_ENABLED", "true")
    monkeypatch.setenv("SCHEDULER_DEMO_INTERVAL_SECONDS", "30")
    monkeypatch.setenv("SCHEDULER_ENQUEUE_MAX_ATTEMPTS", "3")
    monkeypatch.setenv("SCHEDULER_LOG_LEVEL", "debug")
    s = Settings()  # type: ignore[call-arg]
    assert s.scheduler_demo_enabled is True
    assert s.scheduler_demo_interval_seconds == 30
    assert s.scheduler_enqueue_max_attempts == 3
    assert s.scheduler_log_level == "DEBUG"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("scheduler_demo_interval_seconds", 9),
        ("scheduler_demo_interval_seconds", 86401),
        ("scheduler_enqueue_max_attempts", 0),
        ("scheduler_enqueue_max_attempts", 11),
        ("scheduler_shutdown_timeout_seconds", 0),
        ("scheduler_shutdown_timeout_seconds", -1),
        ("scheduler_db_retry_base_seconds", 0),
        ("scheduler_db_retry_cap_seconds", 0),
        ("scheduler_demo_enabled", "maybe"),
        ("scheduler_log_level", "LOUD"),
    ],
)
def test_invalid_values_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        _settings(**{field: value})


@pytest.mark.parametrize("value", [10, 86400])
def test_interval_bounds_accepted(value: int) -> None:
    assert _settings(scheduler_demo_interval_seconds=value).scheduler_demo_interval_seconds == value


def test_cap_below_base_rejected() -> None:
    with pytest.raises(ValidationError, match="SCHEDULER_DB_RETRY_CAP_SECONDS"):
        _settings(scheduler_db_retry_base_seconds=5, scheduler_db_retry_cap_seconds=1)


def test_cap_equal_base_accepted() -> None:
    _settings(scheduler_db_retry_base_seconds=2, scheduler_db_retry_cap_seconds=2)
