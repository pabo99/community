"""Signal handling of the scheduler CLI (main thread, deterministic)."""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import textwrap
import threading
from pathlib import Path
from typing import Any

import pytest
from app.cli import scheduler as cli
from app.config import Settings
from app.worker.signals import install_signal_handlers

from tests._scheduler_fakes import FakeScheduler

_URL = "postgresql+psycopg://user:pw@localhost:5432/community_unit"
_BACKEND = Path(__file__).resolve().parents[1]


def _no_session() -> Any:
    raise AssertionError("session factory must not be used")


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_signal_sets_stop_and_originals_are_restored(sig: signal.Signals) -> None:
    originals = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    stop = threading.Event()
    scheduler = FakeScheduler(on_start=lambda _s: signal.raise_signal(sig))
    code = cli.main(
        settings=Settings(database_url=_URL, scheduler_demo_enabled=True),
        stop=stop,
        session_factory=_no_session,
        scheduler_factory=lambda: scheduler,
    )
    assert code == 0
    assert stop.is_set()
    assert scheduler.shutdown_args == [True]
    for s, handler in originals.items():
        assert signal.getsignal(s) == handler


def test_signal_handler_does_not_log(caplog: pytest.LogCaptureFixture) -> None:
    stop = threading.Event()
    restore = install_signal_handlers(stop, escalate=lambda _signum: None)
    try:
        with caplog.at_level(logging.DEBUG):
            signal.raise_signal(signal.SIGTERM)
            signal.raise_signal(signal.SIGINT)  # second signal escalates (stubbed)
        assert stop.is_set()
        assert caplog.records == []
    finally:
        restore()


def test_second_signal_terminates_the_scheduler_process() -> None:
    code = textwrap.dedent(
        f"""
        import signal
        from app.cli import scheduler as cli
        from app.config import Settings

        class Fake:
            def add_job(self, *a, **k): pass
            def add_listener(self, *a, **k): pass
            def shutdown(self, wait=True): pass
            def start(self, paused=False):
                signal.raise_signal(signal.SIGTERM)  # first: only sets the stop event
                signal.raise_signal(signal.SIGTERM)  # second: default disposition

        cli.main(
            settings=Settings(database_url={_URL!r}, scheduler_demo_enabled=True),
            session_factory=lambda: None,
            scheduler_factory=Fake,
        )
        raise SystemExit(0)
        """
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("SCHEDULER_")}
    env["DATABASE_URL"] = _URL
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=_BACKEND, env=env, timeout=30, check=False
    )
    assert result.returncode == -signal.SIGTERM
