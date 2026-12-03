"""Integration tests for environment-restricted test authentication (M1-13b)."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator

import pytest
from app.config import Settings
from app.integrations.github.oauth import GitHubUser
from app.models.external_identity import PROVIDER_GITHUB, ExternalIdentity
from app.models.job import Job
from app.models.person import Person
from app.models.platform_role import ROLE_SUPERADMIN, PlatformRole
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
_JSON = {"Content-Type": "application/json"}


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


def _count(session: Session, model: type) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


def _snapshot(session: Session) -> tuple[int, ...]:
    return tuple(
        _count(session, m) for m in (Person, ExternalIdentity, PlatformRole, UserSession, Job)
    )


def _identity(session: Session, handle: str) -> ExternalIdentity:
    return session.scalars(
        select(ExternalIdentity).where(
            ExternalIdentity.provider == PROVIDER_GITHUB,
            ExternalIdentity.provider_user_id == handle,
        )
    ).one()


def _login(client: TestClient, handle: str):  # type: ignore[no-untyped-def]
    return client.post(_URL, json={"handle": handle})


# --- invalid input --------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {"handle": ""},
        {"handle": "Admin"},
        {"handle": "demo-admin"},
        {"handle": 1},
        {"handle": "7c1d5a52-3c1e-4d0a-9a53-0d3e5b6a7c10"},
        {"handle": None},
        {"handle": "admin", "person_id": "x"},
        {"handle": "admin", "role": "superadmin"},
        {"handle": "user", "username": "demo-admin"},
        {},
        [],
    ],
)
def test_invalid_bodies_are_422(seeded, payload) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    before = _snapshot(session)
    resp = client.post(_URL, json=payload)
    assert resp.status_code == 422
    assert not resp.headers.get_list("set-cookie")
    assert _snapshot(session) == before


def test_422_does_not_echo_secret_value(seeded) -> None:  # type: ignore[no-untyped-def]
    client, _ = seeded
    resp = client.post(_URL, json={"handle": "SECRET-VALUE-XYZ", "person_id": "PID-XYZ"})
    assert resp.status_code == 422
    assert not resp.headers.get_list("set-cookie")


def test_missing_body_with_json_content_type_is_422(seeded) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    before = _snapshot(session)
    resp = client.post(_URL, headers=_JSON)
    assert resp.status_code == 422
    assert not resp.headers.get_list("set-cookie")
    assert _snapshot(session) == before


# --- missing / conflicting identities -------------------------------------


@pytest.mark.parametrize("handle", ["admin", "user"])
def test_missing_identities_404(wired, handle: str) -> None:  # type: ignore[no-untyped-def]
    client, session = wired
    before = _snapshot(session)
    resp = _login(client, handle)
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Demo identities are not seeded."}
    assert not resp.headers.get_list("set-cookie")
    assert _snapshot(session) == before


def _assert_conflict(client: TestClient, session: Session, handle: str) -> None:
    before = _snapshot(session)
    roles_before = sorted(
        (str(r.person_id), r.role) for r in session.scalars(select(PlatformRole)).all()
    )
    resp = _login(client, handle)
    assert resp.status_code == 409
    assert resp.json() == {"detail": "Demo identities are inconsistent."}
    assert not resp.headers.get_list("set-cookie")
    assert _snapshot(session) == before
    assert (
        sorted((str(r.person_id), r.role) for r in session.scalars(select(PlatformRole)).all())
        == roles_before
    )


def test_unrelated_person_owning_demo_admin(wired) -> None:  # type: ignore[no-untyped-def]
    client, session = wired
    person = Person(display_name="Other")
    session.add(person)
    session.add(
        ExternalIdentity(
            person=person, provider=PROVIDER_GITHUB, provider_user_id="demo-admin", username="x"
        )
    )
    session.commit()
    _assert_conflict(client, session, "admin")
    assert not session.scalars(select(PlatformRole)).all()


def test_admin_without_superadmin_role(seeded) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    role = session.scalars(select(PlatformRole)).one()
    session.delete(role)
    session.commit()
    _assert_conflict(client, session, "admin")


def test_user_with_a_role(seeded) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    session.add(
        PlatformRole(person_id=_identity(session, "demo-user").person_id, role=ROLE_SUPERADMIN)
    )
    session.commit()
    _assert_conflict(client, session, "user")


def test_demo_identity_with_extra_identity(seeded) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    session.add(
        ExternalIdentity(
            person_id=_identity(session, "demo-user").person_id,
            provider="discord",
            provider_user_id="d1",
            username="d",
        )
    )
    session.commit()
    _assert_conflict(client, session, "user")


def test_wrong_username_and_display_name(seeded) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _identity(session, "demo-user").username = "renamed"
    session.commit()
    _assert_conflict(client, session, "user")
    _identity(session, "demo-user").username = "demo-user"
    session.get(Person, _identity(session, "demo-admin").person_id).display_name = "Eve"
    session.commit()
    _assert_conflict(client, session, "admin")


def test_real_numeric_superadmin_is_not_selectable(seeded) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    person = Person(display_name="Real")
    session.add(person)
    session.add(
        ExternalIdentity(
            person=person, provider=PROVIDER_GITHUB, provider_user_id="777", username="real"
        )
    )
    session.flush()
    session.add(PlatformRole(person_id=person.id, role=ROLE_SUPERADMIN))
    session.commit()
    for handle in ("777", "real", str(person.id)):
        assert _login(client, handle).status_code == 422
    # A successful admin login is the seeded demo person, never the real one.
    assert _login(client, "admin").status_code == 204
    me = client.get("/api/me").json()
    assert me["github_username"] == "demo-admin"
    assert me["id"] != str(person.id)


# --- sessions and cookies --------------------------------------------------


def _cookie_headers(resp) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return {h.split("=", 1)[0]: h for h in resp.headers.get_list("set-cookie")}


@pytest.mark.parametrize("handle", ["admin", "user"])
def test_login_204_cookies_and_hashed_session(seeded, settings, handle: str) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    before = _snapshot(session)
    resp = _login(client, handle)
    assert resp.status_code == 204
    assert resp.content == b""
    cookies = _cookie_headers(resp)
    sess = cookies[settings.session_cookie_name]
    csrf = cookies[settings.csrf_cookie_name]
    assert "HttpOnly" in sess
    assert "httponly" not in csrf.lower()
    for header in (sess, csrf):
        assert "samesite=lax" in header.lower()
        assert "Path=/" in header
        assert "Max-Age=28800" in header  # demo sessions: fixed 8 h TTL
        assert "secure" not in header.lower()
    assert _count(session, UserSession) == before[3] + 1
    assert _snapshot(session)[:3] == before[:3]
    raw = client.cookies.get(settings.session_cookie_name)
    csrf_value = client.cookies.get(settings.csrf_cookie_name)
    row = session.scalars(select(UserSession)).one()
    assert raw and raw != row.token_hash and len(row.token_hash) == 64
    assert row.csrf_token == csrf_value
    assert re.search(re.escape(raw), row.token_hash) is None


def test_repeated_logins_are_independent(seeded, settings) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _login(client, "admin")
    first = client.cookies.get(settings.session_cookie_name)
    _login(client, "admin")
    assert client.cookies.get(settings.session_cookie_name) != first
    assert _count(session, UserSession) == 2


def test_logout_invalidates_session(seeded, settings) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _login(client, "admin")
    csrf = client.cookies.get(settings.csrf_cookie_name)
    assert client.get("/api/me").status_code == 200
    out = client.post("/api/auth/logout", headers={settings.csrf_header_name: csrf})
    assert out.status_code == 204
    assert _count(session, UserSession) == 0
    assert client.get("/api/me").status_code == 401


# --- authorization boundaries ----------------------------------------------


def test_admin_authorization(seeded, settings) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _login(client, "admin")
    assert client.get("/api/me").json()["is_superadmin"] is True
    assert client.get("/api/admin/programs").status_code == 200
    body = {"name": "Test Auth Program", "icon": "folder"}
    assert client.post("/api/admin/programs", json=body).status_code == 403
    csrf = client.cookies.get(settings.csrf_cookie_name)
    ok = client.post("/api/admin/programs", json=body, headers={settings.csrf_header_name: csrf})
    assert ok.status_code == 201


def test_user_authorization(seeded, settings) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    roles_before = _count(session, PlatformRole)
    _login(client, "user")
    assert client.get("/api/me").json()["is_superadmin"] is False
    assert client.get("/api/admin/programs").status_code == 403
    csrf = client.cookies.get(settings.csrf_cookie_name)
    resp = client.post(
        "/api/admin/programs",
        json={"name": "Nope", "icon": "folder"},
        headers={settings.csrf_header_name: csrf},
    )
    assert resp.status_code == 403
    assert _count(session, PlatformRole) == roles_before


def test_anonymous_is_401(seeded) -> None:  # type: ignore[no-untyped-def]
    client, _ = seeded
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/admin/programs").status_code == 401


# --- request-time enforcement with real DB ---------------------------------


def test_request_time_flip_creates_no_session(seeded, settings) -> None:  # type: ignore[no-untyped-def]
    from app.config import get_settings

    client, session = seeded
    flipped = Settings.model_construct(**{**settings.model_dump(), "test_auth_enabled": False})
    client.app.dependency_overrides[get_settings] = lambda: flipped
    before = _snapshot(session)
    resp = _login(client, "admin")
    assert resp.status_code == 404
    assert not resp.headers.get_list("set-cookie")
    assert _snapshot(session) == before


# --- logging ---------------------------------------------------------------


def test_success_logs_only_fixed_event(seeded, settings, caplog) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    with caplog.at_level(logging.DEBUG):
        resp = _login(client, "admin")
    assert resp.status_code == 204
    records = [r for r in caplog.records if r.name == "app.auth.test_auth"]
    assert [r.getMessage() for r in records] == ["test_auth_login handle=admin"]
    token = client.cookies.get(settings.session_cookie_name)
    csrf = client.cookies.get(settings.csrf_cookie_name)
    person_id = str(_identity(session, "demo-admin").person_id)
    for secret in (token, csrf, person_id):
        assert secret and secret not in caplog.text


def test_failures_log_nothing_sensitive(wired, caplog) -> None:  # type: ignore[no-untyped-def]
    client, _ = wired
    with caplog.at_level(logging.DEBUG):
        _login(client, "admin")
        client.post(_URL, json={"handle": "SECRET-XYZ"})
    assert "test_auth_login" not in caplog.text
    assert "SECRET-XYZ" not in caplog.text
