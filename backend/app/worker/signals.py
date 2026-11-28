"""Signal handling for graceful worker shutdown.

First SIGTERM/SIGINT sets the stop event (the worker finishes the claimed job,
persists its result, then exits). A second signal restores the default
disposition and re-raises, terminating immediately; the job stays ``running``
until stale recovery.

The handler body only sets the event or escalates: no logging, no database.
Must be installed from the main thread.

Known residual risk: ``threading.Event.set()`` takes an internal lock that is
not reentrant; a signal arriving exactly inside ``Event.wait/set`` could in
theory deadlock. The window is a few bytecodes, and the container SIGKILL after
``stop_grace_period`` is a safe backstop because of lease recovery.
"""

from __future__ import annotations

import signal
import threading
from collections.abc import Callable, Sequence
from types import FrameType


def _terminate_with_default_disposition(signum: int) -> None:
    signal.signal(signum, signal.SIG_DFL)
    signal.raise_signal(signum)


def install_signal_handlers(
    stop: threading.Event,
    *,
    signals: Sequence[signal.Signals] = (signal.SIGTERM, signal.SIGINT),
    escalate: Callable[[int], None] = _terminate_with_default_disposition,
) -> Callable[[], None]:
    """Install handlers; return an idempotent ``restore`` callable."""

    def _handler(signum: int, _frame: FrameType | None) -> None:
        if stop.is_set():
            escalate(signum)
        else:
            stop.set()

    previous = {sig: signal.signal(sig, _handler) for sig in signals}
    restored = False

    def restore() -> None:
        nonlocal restored
        if restored:
            return
        restored = True
        for sig, handler in previous.items():
            signal.signal(sig, handler)

    return restore
