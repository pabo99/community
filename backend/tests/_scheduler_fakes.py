"""Shared fakes for scheduler runner/CLI tests (no real scheduler, no threads)."""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from typing import Any

SECRET = "sentinel-secret-9f3a"
_EVENT_RE = re.compile(r"event=(\w+)")


class FakeScheduler:
    """Records the scheduler calls (and their order) used by the runner."""

    def __init__(
        self,
        order: list[str] | None = None,
        *,
        fail_on: str | None = None,
        interrupt_on: str | None = None,
        shutdown_gate: threading.Event | None = None,
        on_start: Callable[[FakeScheduler], None] | None = None,
        on_shutdown: Callable[[FakeScheduler], None] | None = None,
    ) -> None:
        self.order = order if order is not None else []
        self.fail_on = fail_on
        self.interrupt_on = interrupt_on
        self.shutdown_gate = shutdown_gate
        self.on_start = on_start
        self.on_shutdown = on_shutdown
        self.jobs: list[tuple[Callable[[], object], dict[str, Any]]] = []
        self.listeners: list[tuple[Callable[[Any], None], int]] = []
        self.shutdown_args: list[bool] = []
        self.started = False

    def _maybe_fail(self, name: str) -> None:
        if self.interrupt_on == name:
            raise KeyboardInterrupt
        if self.fail_on == name:
            raise RuntimeError(f"boom {SECRET}")

    def add_job(self, func: Callable[[], object], *args: Any, **kwargs: Any) -> None:
        self.order.append("add_job")
        self._maybe_fail("add_job")
        self.jobs.append((func, kwargs))

    def add_listener(self, callback: Callable[[Any], None], mask: int = 0) -> None:
        self.order.append("add_listener")
        self._maybe_fail("add_listener")
        self.listeners.append((callback, mask))

    def start(self, paused: bool = False) -> None:
        self.order.append("start")
        self._maybe_fail("start")
        self.started = True
        if self.on_start is not None:
            self.on_start(self)

    def shutdown(self, wait: bool = True) -> None:
        self.order.append("shutdown")
        self.shutdown_args.append(wait)
        if self.on_shutdown is not None:
            self.on_shutdown(self)
        if self.shutdown_gate is not None:
            self.shutdown_gate.wait()


class EventOrder(logging.Handler):
    """Appends ``log:<event>`` to ``order`` for every structured log line."""

    def __init__(self, order: list[str]) -> None:
        super().__init__(logging.DEBUG)
        self.order = order

    def emit(self, record: logging.LogRecord) -> None:
        match = _EVENT_RE.search(record.getMessage())
        if match:
            self.order.append(f"log:{match.group(1)}")
