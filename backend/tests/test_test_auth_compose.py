"""Text-level checks that only the Compose `api` service declares TEST_AUTH_ENABLED."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"
_DECL = "TEST_AUTH_ENABLED: ${TEST_AUTH_ENABLED:-false}"


def _block(name: str) -> str:
    if not _COMPOSE.is_file():
        pytest.fail(f"docker-compose.yml not found at {_COMPOSE}.")
    text = _COMPOSE.read_text()
    match = re.search(rf"^  {name}:\n(.*?)(?=^  \S|^\S|\Z)", text, re.S | re.M)
    assert match, f"{name} service not found"
    return match.group(1)


def test_api_declares_test_auth_default_false() -> None:
    assert _DECL in _block("api")


@pytest.mark.parametrize("service", ["worker", "scheduler", "frontend", "db"])
def test_other_services_do_not_declare_it(service: str) -> None:
    assert "TEST_AUTH_ENABLED" not in _block(service)
