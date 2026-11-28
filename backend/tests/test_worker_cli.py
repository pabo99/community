"""Tests for the ``python -m app.cli.worker`` entry point (no live database)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from app.cli import worker as cli
from app.config import get_settings
from app.worker.handlers import HandlerRegistry

_PASSWORD = "dummy-secret-pw"
_URL = f"postgresql+psycopg://user:{_PASSWORD}@localhost:5432/community_unit"
_BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _restore_state() -> Iterator[None]:
    app_logger = logging.getLogger("app")
    level = app_logger.level
    get_settings.cache_clear()
    yield
    app_logger.setLevel(level)
    get_settings.cache_clear()


def _no_session() -> object:
    raise AssertionError("session factory must not be used")


def test_invalid_env_returns_2_without_leaking(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", _URL)
    monkeypatch.setenv("WORKER_POLL_INTERVAL_SECONDS", "0")
    assert cli.main(install_signals=False) == 2
    captured = capsys.readouterr()
    assert "worker_poll_interval_seconds" in captured.err
    assert _PASSWORD not in captured.out + captured.err


def test_invalid_env_subprocess_exit_code() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("WORKER_")}
    env["DATABASE_URL"] = _URL
    env["WORKER_DB_BACKOFF_CAP_SECONDS"] = "0"
    proc = subprocess.run(
        [sys.executable, "-m", "app.cli.worker"],
        cwd=_BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 2
    assert _PASSWORD not in proc.stdout + proc.stderr


def test_preset_stop_exits_cleanly_without_database(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("DATABASE_URL", _URL)
    stop = threading.Event()
    stop.set()
    with caplog.at_level(logging.INFO, logger="app.worker"):
        code = cli.main(stop=stop, install_signals=False, session_factory=_no_session)  # type: ignore[arg-type]
    assert code == 0
    text = caplog.text
    for event in ("worker_started", "worker_stopping", "worker_stopped"):
        assert f"event={event}" in text
    assert "event=no_handlers_registered" not in text
    assert _PASSWORD not in text


def test_registration_mismatch_returns_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", _URL)
    registry = HandlerRegistry()
    registry.register("orphan.job", lambda job: None)
    monkeypatch.setattr(cli, "build_handler_registry", lambda: registry)
    stop = threading.Event()
    stop.set()
    code = cli.main(stop=stop, install_signals=False, session_factory=_no_session)  # type: ignore[arg-type]
    assert code == 2
    assert "orphan.job" in capsys.readouterr().err


def test_configure_logging_keeps_third_party_at_warning() -> None:
    cli.configure_logging("DEBUG")
    assert logging.getLogger("app").level == logging.DEBUG
    assert logging.getLogger("sqlalchemy.engine").getEffectiveLevel() >= logging.WARNING
