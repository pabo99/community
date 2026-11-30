"""Text-level checks of the scheduler Compose service (no YAML dependency).

docker-compose.yml is not mounted into the test container, so the file-based
checks are skipped there and run when pytest is executed from a checkout
(`cd backend && uv run pytest tests/test_scheduler_compose.py`).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from app.config import Settings

_COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"
_URL = "postgresql+psycopg://user:pass@db:5432/community"
_GRACE_SECONDS = 15
_MIN_MARGIN_SECONDS = 5


def _scheduler_block() -> str:
    if not _COMPOSE.is_file():
        pytest.skip("docker-compose.yml is not available in this environment")
    text = _COMPOSE.read_text()
    match = re.search(r"^  scheduler:\n(.*?)(?=^  \S|^\S)", text, re.S | re.M)
    assert match, "scheduler service not found"
    return match.group(1)


def test_service_declaration() -> None:
    block = _scheduler_block()
    assert 'profiles: ["scheduler"]' in block
    assert 'command: ["python", "-m", "app.cli.scheduler"]' in block
    assert "restart: on-failure" in block
    assert f"stop_grace_period: {_GRACE_SECONDS}s" in block
    assert re.search(r"depends_on:\n\s+db:\n\s+condition: service_healthy", block)
    assert "context: ./backend" in block


def test_no_ports_or_healthcheck() -> None:
    block = _scheduler_block()
    assert not re.search(r"^\s*ports:", block, re.M)
    assert not re.search(r"^\s*healthcheck:", block, re.M)


def test_demo_disabled_by_default() -> None:
    block = _scheduler_block()
    assert "SCHEDULER_DEMO_ENABLED: ${SCHEDULER_DEMO_ENABLED:-false}" in block


def test_compose_shutdown_timeout_leaves_margin() -> None:
    block = _scheduler_block()
    name = "SCHEDULER_SHUTDOWN_TIMEOUT_SECONDS"
    match = re.search(name + r": \$\{" + name + r":-(\d+(?:\.\d+)?)\}", block)
    assert match
    assert float(match.group(1)) <= _GRACE_SECONDS - _MIN_MARGIN_SECONDS


def test_settings_default_shutdown_timeout_leaves_margin() -> None:
    default = Settings(database_url=_URL).scheduler_shutdown_timeout_seconds
    assert default <= _GRACE_SECONDS - _MIN_MARGIN_SECONDS
