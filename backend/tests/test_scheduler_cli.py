"""Tests for the ``python -m app.cli.scheduler`` entry point (no live database)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from app.cli import scheduler as cli
from app.config import Settings, get_settings
from app.jobs.definitions import register_job_definitions
from app.scheduler.schedules import (
    ScheduleConfigError,
    build_schedules,
    validate_schedule_definitions,
)

from tests._scheduler_fakes import FakeScheduler

_PASSWORD = "dummy-secret-pw"
_URL = f"postgresql+psycopg://user:{_PASSWORD}@localhost:5432/community_unit"
_BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _restore_state() -> Iterator[None]:
    app_logger = logging.getLogger("app")
    aps = logging.getLogger("apscheduler")
    state = (app_logger.level, aps.level, aps.propagate, list(aps.handlers))
    get_settings.cache_clear()
    yield
    app_logger.setLevel(state[0])
    aps.setLevel(state[1])
    aps.propagate = state[2]
    aps.handlers[:] = state[3]
    get_settings.cache_clear()


def _settings(**kw: Any) -> Settings:
    return Settings(database_url=_URL, **kw)


def _no_session() -> Any:
    raise AssertionError("session factory must not be used")


def _forbidden_factory() -> Any:
    raise AssertionError("scheduler must not be created")


@pytest.fixture
def lazy_spies(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    counts = {"sessionmaker": 0, "engine": 0}

    def fake_sessionmaker() -> Any:
        counts["sessionmaker"] += 1
        return _no_session

    class FakeEngine:
        def dispose(self) -> None:
            counts["engine"] += 1

    monkeypatch.setattr(cli, "get_sessionmaker", fake_sessionmaker)
    monkeypatch.setattr(cli, "get_engine", lambda: FakeEngine())
    return counts


def test_invalid_env_returns_2_without_leaking(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", _URL)
    monkeypatch.setenv("SCHEDULER_SHUTDOWN_TIMEOUT_SECONDS", "0")
    assert cli.main(install_signals=False) == 2
    captured = capsys.readouterr()
    assert "scheduler_shutdown_timeout_seconds" in captured.err
    assert _PASSWORD not in captured.out + captured.err


def test_invalid_env_subprocess_exit_code() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("SCHEDULER_")}
    env["DATABASE_URL"] = _URL
    env["SCHEDULER_LOG_LEVEL"] = "LOUD"
    proc = subprocess.run(
        [sys.executable, "-m", "app.cli.scheduler"],
        cwd=_BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 2
    assert _PASSWORD not in proc.stdout + proc.stderr


def test_default_subprocess_exits_0_without_schedules() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("SCHEDULER_")}
    env["DATABASE_URL"] = _URL
    proc = subprocess.run(
        [sys.executable, "-m", "app.cli.scheduler"],
        cwd=_BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0
    assert "event=no_schedules_enabled" in proc.stdout
    assert _PASSWORD not in proc.stdout + proc.stderr


def test_invalid_schedule_configuration_returns_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(_settings: Settings) -> Any:
        raise ScheduleConfigError(f"schedule 'x': {_PASSWORD}")

    monkeypatch.setattr(cli, "build_schedules", broken)
    code = cli.main(
        settings=_settings(scheduler_demo_enabled=True),
        install_signals=False,
        scheduler_factory=_forbidden_factory,
    )
    assert code == 2
    captured = capsys.readouterr()
    assert captured.err.strip() == "Invalid scheduler configuration"
    assert _PASSWORD not in captured.out + captured.err


def test_no_schedules_enabled_exits_0_without_touching_anything(
    caplog: pytest.LogCaptureFixture, lazy_spies: dict[str, int]
) -> None:
    with caplog.at_level(logging.INFO, logger="app.cli.scheduler"):
        code = cli.main(
            settings=_settings(),
            install_signals=False,
            session_factory=_no_session,
            scheduler_factory=_forbidden_factory,
        )
    assert code == 0
    assert "event=no_schedules_enabled" in caplog.text
    assert _PASSWORD not in caplog.text
    # Defaults are resolved lazily and never when nothing is enabled: no engine.
    assert lazy_spies == {"sessionmaker": 0, "engine": 0}


def test_no_schedules_does_not_install_signal_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(_stop: threading.Event) -> Any:
        raise AssertionError("signals must not be installed")

    monkeypatch.setattr(cli, "install_signal_handlers", forbidden)
    assert cli.main(settings=_settings()) == 0


def test_enabled_demo_registers_exactly_the_demo_definition(
    monkeypatch: pytest.MonkeyPatch, lazy_spies: dict[str, int]
) -> None:
    calls: list[str] = []

    def spy(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(*args: Any) -> Any:
            calls.append(name)
            return real(*args)

        return wrapper

    monkeypatch.setattr(
        "app.cli.scheduler.register_job_definitions", spy("register", register_job_definitions)
    )
    monkeypatch.setattr("app.cli.scheduler.build_schedules", spy("build", build_schedules))
    monkeypatch.setattr(
        "app.cli.scheduler.validate_schedule_definitions",
        spy("validate", validate_schedule_definitions),
    )
    scheduler = FakeScheduler(on_start=lambda s: stop.set())
    stop = threading.Event()
    code = cli.main(
        settings=_settings(scheduler_demo_enabled=True),
        stop=stop,
        install_signals=False,
        scheduler_factory=lambda: scheduler,
    )
    assert code == 0
    assert calls == ["register", "build", "validate"]
    ((_func, kwargs),) = scheduler.jobs
    assert kwargs["id"] == "demo.deterministic.periodic"
    # Defaults resolved lazily inside main(): one sessionmaker, engine disposed once.
    assert lazy_spies == {"sessionmaker": 1, "engine": 1}


def test_preset_stop_exits_cleanly_and_disposes() -> None:
    stop = threading.Event()
    stop.set()
    disposed: list[bool] = []
    scheduler = FakeScheduler()
    code = cli.main(
        settings=_settings(scheduler_demo_enabled=True),
        stop=stop,
        install_signals=False,
        session_factory=_no_session,
        dispose=lambda: disposed.append(True),
        scheduler_factory=lambda: scheduler,
    )
    assert code == 0
    assert disposed == [True]
    assert scheduler.shutdown_args == [True]


def test_install_signals_false_installs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(_stop: threading.Event) -> Any:
        raise AssertionError("signals must not be installed")

    monkeypatch.setattr(cli, "install_signal_handlers", forbidden)
    stop = threading.Event()
    stop.set()
    code = cli.main(
        settings=_settings(scheduler_demo_enabled=True),
        stop=stop,
        install_signals=False,
        session_factory=_no_session,
        scheduler_factory=lambda: FakeScheduler(),
    )
    assert code == 0


def test_startup_failure_returns_1_and_disposes(caplog: pytest.LogCaptureFixture) -> None:
    disposed: list[bool] = []
    with caplog.at_level(logging.INFO, logger="app.scheduler.runner"):
        code = cli.main(
            settings=_settings(scheduler_demo_enabled=True),
            stop=threading.Event(),
            install_signals=False,
            session_factory=_no_session,
            dispose=lambda: disposed.append(True),
            scheduler_factory=lambda: FakeScheduler(fail_on="start"),
        )
    assert code == 1
    assert disposed == [True]
    assert "event=scheduler_startup_failed" in caplog.text
    assert "sentinel-secret" not in caplog.text


def test_signal_installation_failure_disposes_and_returns_1(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(_stop: threading.Event) -> Any:
        raise RuntimeError("sentinel-secret-signal")

    monkeypatch.setattr(cli, "install_signal_handlers", broken)
    disposed: list[bool] = []
    with caplog.at_level(logging.INFO, logger="app.cli.scheduler"):
        code = cli.main(
            settings=_settings(scheduler_demo_enabled=True),
            session_factory=_no_session,
            dispose=lambda: disposed.append(True),
            scheduler_factory=_forbidden_factory,
        )
    assert code == 1
    assert disposed == [True]
    assert "event=scheduler_startup_failed" in caplog.text
    assert "sentinel-secret" not in caplog.text


def test_configure_logging_restricts_apscheduler_logger(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    cli.configure_logging("DEBUG")
    assert logging.getLogger("app").level == logging.DEBUG
    aps = logging.getLogger("apscheduler.executors.default")
    assert logging.getLogger("apscheduler").propagate is False
    try:
        raise ValueError("sentinel-secret-aps")
    except ValueError:
        aps.exception('Job "x" raised an exception')
        aps.critical("sentinel-secret-aps")
        aps.warning("sentinel-secret-aps")
    out = capsys.readouterr()
    assert "sentinel-secret-aps" not in out.out + out.err + caplog.text
    assert "sentinel-secret-aps" not in caplog.text


def test_configure_logging_is_idempotent() -> None:
    cli.configure_logging("INFO")
    cli.configure_logging("INFO")
    handlers = logging.getLogger("apscheduler").handlers
    assert sum(isinstance(h, logging.NullHandler) for h in handlers) == 1
