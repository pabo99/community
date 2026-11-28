"""Unit tests for graceful-shutdown signal handling."""

from __future__ import annotations

import signal
import subprocess
import sys
import threading
from collections.abc import Iterator

import pytest
from app.worker.signals import install_signal_handlers


@pytest.fixture
def stop() -> Iterator[threading.Event]:
    event = threading.Event()
    yield event


def test_first_signal_sets_event_and_restore_reinstates(stop: threading.Event) -> None:
    originals = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    escalated: list[int] = []
    restore = install_signal_handlers(stop, escalate=escalated.append)
    try:
        signal.raise_signal(signal.SIGTERM)
        assert stop.is_set()
        assert escalated == []
        signal.raise_signal(signal.SIGINT)
        assert escalated == [signal.SIGINT]
    finally:
        restore()
    restore()  # idempotent
    for sig, handler in originals.items():
        assert signal.getsignal(sig) == handler


def test_second_sigterm_terminates_process() -> None:
    code = (
        "import signal, threading\n"
        "from app.worker.signals import install_signal_handlers\n"
        "stop = threading.Event()\n"
        "install_signal_handlers(stop)\n"
        "signal.raise_signal(signal.SIGTERM)\n"
        "assert stop.is_set()\n"
        "signal.raise_signal(signal.SIGTERM)\n"
        "raise SystemExit(0)\n"
    )
    result = subprocess.run([sys.executable, "-c", code], timeout=15, check=False)
    assert result.returncode == -signal.SIGTERM
