"""Unit tests for test-auth settings, mounting, and request-time enforcement (M1-13b)."""

from __future__ import annotations

import logging

import pytest
from app.config import Settings, get_settings
from app.main import create_app
from fastapi.testclient import TestClient
from pydantic import ValidationError

_DB = "postgresql+psycopg://u:SENTINEL_SECRET@dbhost:5432/x"


def _settings(environment: str = "development", enabled: bool = False) -> Settings:
    return Settings(database_url=_DB, environment=environment, test_auth_enabled=enabled)


def test_default_is_false() -> None:
    assert Settings(database_url=_DB).test_auth_enabled is False


@pytest.mark.parametrize("environment", ["development", "test", "Development", "TEST"])
def test_enabled_valid_in_allowed_environments(environment: str) -> None:
    s = _settings(environment, True)
    assert s.test_auth_enabled and s.is_test_auth_allowed


@pytest.mark.parametrize(
    "environment", ["production", "prod", "staging", "", " ", "tests", "anything"]
)
def test_enabled_fails_elsewhere_without_echo(environment: str) -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(environment, True)
    text = str(exc.value)
    assert "TEST_AUTH_ENABLED is only allowed" in text
    assert "SENTINEL_SECRET" not in text
    assert "anything" not in text.replace("TEST_AUTH_ENABLED", "")


@pytest.mark.parametrize("environment", ["production", "staging", ""])
def test_disabled_valid_everywhere(environment: str) -> None:
    assert _settings(environment, False).test_auth_enabled is False


@pytest.mark.parametrize("environment", ["development", "test", "production", "staging", "x"])
def test_allow_list_shared_with_demo_data(environment: str) -> None:
    s = _settings(environment, False)
    assert s.is_test_auth_allowed == s.is_demo_data_allowed


def test_env_var_construction_fails_for_any_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings is shared, so worker/scheduler construction fails identically."""
    monkeypatch.setenv("DATABASE_URL", _DB)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("TEST_AUTH_ENABLED", "true")
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError):
            get_settings()
    finally:
        get_settings.cache_clear()


def _mounted(app) -> bool:  # type: ignore[no-untyped-def]
    """True if the test-auth router is included (FastAPI includes routers lazily)."""
    return any(
        getattr(getattr(r, "original_router", None), "prefix", None) == "/api/test-auth"
        for r in app.routes
    )


@pytest.mark.parametrize("environment", ["development", "production"])
def test_disabled_router_not_mounted(environment: str) -> None:
    settings = _settings(environment, False)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    assert not _mounted(app)
    client = TestClient(app)
    resp = client.post("/api/test-auth/login", json={"handle": "admin"})
    assert resp.status_code == 404
    assert not resp.headers.get_list("set-cookie")


def test_disabled_not_in_openapi() -> None:
    settings = _settings("development", False)
    app = create_app(settings)
    assert "/api/test-auth/login" not in TestClient(app).get("/openapi.json").json()["paths"]


def test_enabled_router_mounted_and_in_openapi() -> None:
    settings = _settings("test", True)
    app = create_app(settings)
    assert _mounted(app)
    assert "/api/test-auth/login" in TestClient(app).get("/openapi.json").json()["paths"]


@pytest.mark.parametrize(
    ("enabled", "environment", "expected"),
    [(False, "development", False), (True, "development", True), (True, "test", True)],
)
def test_auth_config_endpoint(enabled: bool, environment: str, expected: bool) -> None:
    settings = _settings(environment, enabled)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    resp = TestClient(app).get("/api/auth/config")
    assert resp.status_code == 200
    assert resp.json() == {"test_auth_enabled": expected}
    assert list(resp.json()) == ["test_auth_enabled"]
    assert not resp.headers.get_list("set-cookie")


def test_auth_config_false_when_disabled_in_production() -> None:
    settings = _settings("production", False)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    assert TestClient(app).get("/api/auth/config").json() == {"test_auth_enabled": False}


def test_auth_config_false_when_flag_true_but_env_flipped() -> None:
    enabled = _settings("development", True)
    app = create_app(enabled)
    flipped = Settings.model_construct(**{**enabled.model_dump(), "environment": "production"})
    app.dependency_overrides[get_settings] = lambda: flipped
    assert TestClient(app).get("/api/auth/config").json() == {"test_auth_enabled": False}


@pytest.mark.parametrize(("flag", "environment"), [(False, "development"), (True, "production")])
def test_request_time_enforcement(flag: bool, environment: str, caplog) -> None:  # type: ignore[no-untyped-def]
    enabled = _settings("development", True)
    app = create_app(enabled)  # router mounted
    assert _mounted(app)
    other = Settings.model_construct(
        **{**enabled.model_dump(), "test_auth_enabled": flag, "environment": environment}
    )
    app.dependency_overrides[get_settings] = lambda: other
    with caplog.at_level(logging.DEBUG):
        resp = TestClient(app).post("/api/test-auth/login", json={"handle": "admin"})
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Not Found"}
    assert not resp.headers.get_list("set-cookie")
    assert "test_auth_login" not in caplog.text
