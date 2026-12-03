"""Text-level checks that published Compose ports bind to loopback by default.

Requires docker-compose.yml and .env.example (mounted read-only by
`make test-backend`, or present in a repository checkout). Missing files fail.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_COMPOSE = _ROOT / "docker-compose.yml"
_ENV_EXAMPLE = _ROOT / ".env.example"
_API_LINE = '- "${API_BIND_ADDRESS:-127.0.0.1}:${API_PORT}:8000"'
_FRONTEND_LINE = '- "${FRONTEND_BIND_ADDRESS:-127.0.0.1}:${FRONTEND_PORT}:5173"'
_SERVICES = ["db", "api", "worker", "scheduler", "frontend"]


def _read(path: Path) -> str:
    if not path.is_file():
        pytest.fail(
            f"{path.name} not found at {path}: `make test-backend` must mount it "
            "read-only or the tests must run from a repository checkout (CI)."
        )
    return path.read_text()


def _block(name: str) -> str:
    match = re.search(rf"^  {name}:\n(.*?)(?=^  \S|^\S|\Z)", _read(_COMPOSE), re.S | re.M)
    assert match, f"{name} service not found"
    return match.group(1)


def _ports(name: str) -> list[str]:
    match = re.search(r"^    ports:\n((?:      .*\n?)*)", _block(name), re.M)
    if not match:
        return []
    return [line.strip() for line in match.group(1).splitlines() if line.strip().startswith("- ")]


def test_api_single_loopback_port() -> None:
    assert _ports("api") == [_API_LINE]


def test_frontend_single_loopback_port() -> None:
    assert _ports("frontend") == [_FRONTEND_LINE]


def test_every_published_port_has_explicit_bind_address() -> None:
    ok = re.compile(r'^- "(\$\{[A-Z_]+_BIND_ADDRESS:-127\.0\.0\.1\}|127\.0\.0\.1):')
    for service in _SERVICES:
        for entry in _ports(service):
            assert ok.match(entry), f"{service}: {entry} lacks explicit bind"


def test_default_bind_is_exactly_loopback() -> None:
    defaults = re.findall(r"\$\{(\w+_BIND_ADDRESS):-([^}]*)\}", _read(_COMPOSE))
    assert len(defaults) == 2
    assert all(value == "127.0.0.1" for _, value in defaults)


def test_variable_names_are_approved_and_distinct() -> None:
    assert "${API_BIND_ADDRESS:-" in "".join(_ports("api"))
    assert "${FRONTEND_BIND_ADDRESS:-" in "".join(_ports("frontend"))
    assert "FRONTEND_BIND_ADDRESS" not in "".join(_ports("api"))
    assert "API_BIND_ADDRESS" not in "".join(_ports("frontend"))


@pytest.mark.parametrize("service", ["db", "worker", "scheduler"])
def test_internal_services_publish_nothing(service: str) -> None:
    assert _ports(service) == []


def test_internal_hosts_preserved() -> None:
    assert '"uvicorn", "app.main:app", "--host", "0.0.0.0"' in _block("api")
    assert '"--host", "0.0.0.0", "--port", "5173"' in _block("frontend")


def test_env_example_documents_variables_and_warning() -> None:
    if not _ENV_EXAMPLE.is_file():
        pytest.fail(
            ".env.example not found: `make test-backend` must mount it read-only "
            "(-v ./.env.example:/.env.example:ro) or the tests must run from a "
            "repository checkout (CI)."
        )
    text = _ENV_EXAMPLE.read_text()
    assert "API_BIND_ADDRESS" in text
    assert "FRONTEND_BIND_ADDRESS" in text
    assert "TEST_AUTH_ENABLED=true" in text
