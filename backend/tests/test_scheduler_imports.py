"""Importing scheduler modules must have no side effects."""

from __future__ import annotations

import subprocess
import sys

_CODE = """
import threading
from unittest import mock
import sqlalchemy
before_threads = threading.enumerate()
import app.services.jobs.payloads as payloads
before_types = payloads.registered_types()
with mock.patch.object(sqlalchemy, "create_engine", side_effect=AssertionError("engine")):
    import app.scheduler.slots, app.scheduler.events
    import app.scheduler.schedules, app.scheduler.enqueue
    import app.scheduler.runner, app.cli.scheduler
import app.db.engine as eng
assert not eng.get_engine.cache_info().currsize if hasattr(eng.get_engine, "cache_info") else True
assert threading.enumerate() == before_threads
assert payloads.registered_types() == before_types
import sys
for name in ("app.worker.runner", "app.worker.handlers", "app.worker.demo_handler"):
    assert name not in sys.modules, name
import apscheduler.schedulers.base as base
import gc
assert not [o for o in gc.get_objects() if isinstance(o, base.BaseScheduler)]
"""


def test_import_has_no_side_effects() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _CODE], timeout=30, check=False, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
