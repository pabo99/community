"""Login-CSRF hardening for ``POST /api/test-auth/login`` (hardening C).

Precedence: gate (404) > Sec-Fetch-Site (403) > Content-Type (415) > body (422).
"""

# mypy: disable-error-code="no-untyped-def,unused-ignore"
from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest
from app.config import Settings, get_settings
from app.integrations.github.oauth import GitHubUser
from app.main import create_app
from app.models.external_identity import ExternalIdentity
from app.models.job import Job
from app.models.person import Person
from app.models.platform_role import PlatformRole
from app.models.session import UserSession
from app.seeds import demo_users
from app.seeds.demo_users import seed_demo_users
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from tests.integration.conftest_auth import build_client

pytestmark = pytest.mark.integration

_URL = "/api/test-auth/login"
_GH = GitHubUser(id="777", login="real", name="Real")
_VALID = b'{"handle": "admin"}'
_SENTINEL = "SENTINEL-VALUE-XYZ"


def _settings() -> Settings:
    return Settings(
        database_url="postgresql+psycopg://unused",
        environment="test",
        test_auth_enabled=True,
        session_ttl_seconds=3600,
    )


@pytest.fixture
def settings() -> Settings:
    return _settings()


@pytest.fixture
def wired(
    migrated_engine: Engine, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, Session]]:
    monkeypatch.setattr(demo_users, "get_settings", lambda: settings)
    for client, session, _gh in build_client(migrated_engine, settings, _GH):
        yield client, session


@pytest.fixture
def seeded(wired: tuple[TestClient, Session]) -> tuple[TestClient, Session]:
    client, session = wired
    seed_demo_users(session)
    session.commit()
    return client, session


def _snapshot(session: Session) -> tuple[int, ...]:
    return tuple(
        session.scalar(select(func.count()).select_from(m)) or 0
        for m in (Person, ExternalIdentity, PlatformRole, UserSession, Job)
    )


def _post(client: TestClient, headers: dict[str, str], content: bytes | None = _VALID):
    return client.post(_URL, content=content, headers=headers)


def _assert_rejected(client, session, resp, status: int, before) -> None:
    assert resp.status_code == status
    assert not resp.headers.get_list("set-cookie")
    assert not client.cookies
    assert _snapshot(session) == before
    assert _SENTINEL not in resp.text
    assert _SENTINEL not in str(resp.headers)


# --- accepted ---------------------------------------------------------------


@pytest.mark.parametrize(
    "ctype",
    [
        "application/json",
        "Application/JSON",
        "application/json; charset=utf-8",
        "application/json;charset=UTF-8",
        'application/json; charset="utf-8"',
    ],
)
def test_json_content_types_accepted(seeded, settings, ctype: str) -> None:
    client, session = seeded
    before = _snapshot(session)
    resp = _post(client, {"Content-Type": ctype})
    assert resp.status_code == 204
    names = {h.split("=", 1)[0] for h in resp.headers.get_list("set-cookie")}
    assert names == {settings.session_cookie_name, settings.csrf_cookie_name}
    assert _snapshot(session)[3] == before[3] + 1
    assert _snapshot(session)[:3] == before[:3]


@pytest.mark.parametrize("site", ["same-origin", "none", "SAME-ORIGIN", " none "])
def test_fetch_site_allowed_values(seeded, site: str) -> None:
    client, session = seeded
    resp = _post(client, {"Content-Type": "application/json", "Sec-Fetch-Site": site})
    assert resp.status_code == 204


def test_fetch_site_absent_allowed(seeded) -> None:
    client, _ = seeded
    assert "sec-fetch-site" not in client.build_request("POST", _URL).headers
    assert client.post(_URL, json={"handle": "user"}).status_code == 204


# --- 415 --------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Content-Type": ""},
        {"Content-Type": "text/plain"},
        {"Content-Type": "application/x-www-form-urlencoded"},
        {"Content-Type": "multipart/form-data; boundary=x"},
        {"Content-Type": "application/vnd.api+json"},
        {"Content-Type": "application/json-patch+json"},
        {"Content-Type": "application/jsonp"},
        {"Content-Type": "application/json, text/plain"},
        {"Content-Type": "application/json; charset=iso-8859-1"},
        {"Content-Type": "application/json; charset=utf-8; charset=utf-8"},
        {"Content-Type": "application/json; unknown=1"},
        {"Content-Type": f"{_SENTINEL}/{_SENTINEL}"},
    ],
)
def test_wrong_content_type_is_415(seeded, headers: dict[str, str]) -> None:
    client, session = seeded
    before = _snapshot(session)
    resp = _post(client, headers)
    _assert_rejected(client, session, resp, 415, before)
    assert resp.json() == {"detail": "Content-Type must be application/json"}


def test_415_for_form_and_empty_body(seeded) -> None:
    client, session = seeded
    before = _snapshot(session)
    _assert_rejected(client, session, client.post(_URL), 415, before)
    resp = client.post(_URL, data={"handle": "admin"})
    _assert_rejected(client, session, resp, 415, before)


def test_wrong_type_beats_malformed_body(seeded) -> None:
    client, session = seeded
    before = _snapshot(session)
    resp = _post(client, {"Content-Type": "text/plain"}, b"{not json " + _SENTINEL.encode())
    _assert_rejected(client, session, resp, 415, before)


# --- 403 --------------------------------------------------------------------


@pytest.mark.parametrize(
    "site", ["cross-site", "same-site", "", "  ", _SENTINEL, "same-origin, none"]
)
def test_disallowed_fetch_site_is_403(seeded, site: str) -> None:
    client, session = seeded
    before = _snapshot(session)
    resp = _post(client, {"Content-Type": "application/json", "Sec-Fetch-Site": site})
    _assert_rejected(client, session, resp, 403, before)
    assert resp.json() == {"detail": "Forbidden"}


def test_403_precedes_415_and_422(seeded) -> None:
    client, session = seeded
    before = _snapshot(session)
    cross = {"Sec-Fetch-Site": "cross-site"}
    both = _post(client, {**cross, "Content-Type": "text/plain"})
    _assert_rejected(client, session, both, 403, before)
    nothing = _post(client, cross, None)
    _assert_rejected(client, session, nothing, 403, before)
    bad_json = _post(client, {**cross, "Content-Type": "application/json"}, b"{not json")
    _assert_rejected(client, session, bad_json, 403, before)


# --- 422 unchanged -----------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        None,
        b"",
        b"{not json",
        b"\xff\xfe",
        b'{"handle": "admin", "extra": 1}',
        b'{"handle": "nope"}',
        b"[]",
        b"null",
    ],
)
def test_valid_content_type_bad_body_is_422(seeded, content) -> None:
    client, session = seeded
    before = _snapshot(session)
    resp = _post(client, {"Content-Type": "application/json; charset=utf-8"}, content)
    _assert_rejected(client, session, resp, 422, before)
    assert isinstance(resp.json()["detail"], list)


def test_422_does_not_echo_body_values(seeded) -> None:
    client, session = seeded
    before = _snapshot(session)
    body = f'{{"handle": "{_SENTINEL}", "{_SENTINEL}": "{_SENTINEL}"}}'.encode()
    resp = _post(client, {"Content-Type": "application/json"}, body)
    _assert_rejected(client, session, resp, 422, before)
    malformed = _post(client, {"Content-Type": "application/json"}, b"{" + _SENTINEL.encode())
    _assert_rejected(client, session, malformed, 422, before)


# --- gate first --------------------------------------------------------------

_BAD_REQUESTS = [
    ({}, _VALID),
    ({"Content-Type": "text/plain"}, _VALID),
    ({"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"}, _VALID),
    ({"Content-Type": "application/json"}, b"{not json"),
    ({"Content-Type": "application/json"}, None),
    ({"Content-Type": "text/plain", "Sec-Fetch-Site": "cross-site"}, b"{"),
]


@pytest.mark.parametrize(("headers", "content"), _BAD_REQUESTS)
def test_request_time_gate_is_checked_first(seeded, settings, headers, content) -> None:
    client, session = seeded
    flipped = Settings.model_construct(**{**settings.model_dump(), "test_auth_enabled": False})
    client.app.dependency_overrides[get_settings] = lambda: flipped
    before = _snapshot(session)
    resp = _post(client, headers, content)
    _assert_rejected(client, session, resp, 404, before)
    assert resp.json() == {"detail": "Not Found"}


@pytest.mark.parametrize(("headers", "content"), _BAD_REQUESTS)
def test_disabled_router_not_mounted_is_404(headers, content) -> None:
    settings = Settings(database_url="postgresql+psycopg://unused", environment="development")
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    client = TestClient(app)
    resp = client.post(_URL, content=content, headers=headers)
    assert resp.status_code == 404
    assert not resp.headers.get_list("set-cookie")
    assert _URL not in client.get("/openapi.json").json()["paths"]


# --- preflight / OpenAPI -----------------------------------------------------


def test_preflight_gets_no_cors_headers(seeded) -> None:
    client, session = seeded
    before = _snapshot(session)
    resp = client.options(
        _URL,
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert resp.status_code == 405
    assert not [h for h in resp.headers if h.lower().startswith("access-control-")]
    assert not resp.headers.get_list("set-cookie")
    assert _snapshot(session) == before


def test_openapi_documents_json_body(seeded) -> None:
    client, _ = seeded
    op = client.get("/openapi.json").json()["paths"][_URL]["post"]
    schema = op["requestBody"]["content"]["application/json"]["schema"]
    assert op["requestBody"]["required"] is True
    assert "handle" in schema["properties"]


# --- logging -----------------------------------------------------------------


def test_rejections_log_fixed_events_only(seeded, caplog) -> None:
    client, _ = seeded
    with caplog.at_level(logging.DEBUG):
        _post(client, {"Content-Type": "application/json", "Sec-Fetch-Site": _SENTINEL})
        _post(client, {"Content-Type": f"{_SENTINEL}/x"}, _SENTINEL.encode())
    records = [r.getMessage() for r in caplog.records if r.name == "app.auth.test_auth"]
    assert records == [
        "test_auth_login_rejected reason=fetch_site",
        "test_auth_login_rejected reason=content_type",
    ]
    assert _SENTINEL not in caplog.text
