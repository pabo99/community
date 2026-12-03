"""Integration tests for demo session authorization (hardening A).

Demo sessions (persons holding the exact synthetic ``demo-admin``/``demo-user``
GitHub identities) authorize requests only while the test-auth gate
(``Settings.is_test_auth_active``) is active, within an effective eight-hour
lifetime, and only while the demo identity is exactly what the seed creates.
Real OAuth sessions are unaffected.
"""

# mypy: disable-error-code="no-untyped-def,unused-ignore"
from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from app.auth.dependencies import get_current_session
from app.auth.tokens import generate_token, hash_token
from app.config import Settings, get_settings
from app.integrations.github.oauth import GitHubUser
from app.models.external_identity import PROVIDER_GITHUB, ExternalIdentity
from app.models.job import Job
from app.models.person import Person
from app.models.platform_role import ROLE_SUPERADMIN, PlatformRole
from app.models.session import OAuthState, UserSession
from app.seeds import demo_users
from app.seeds.demo_users import seed_demo_users
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, func, select
from sqlalchemy.orm import Session
from starlette.requests import Request

from tests.integration.conftest_auth import build_client

pytestmark = pytest.mark.integration

_LOGIN = "/api/test-auth/login"
_GH = GitHubUser(id="777", login="real", name="Real")
_EIGHT_HOURS = timedelta(hours=8)
_PRODUCTION_LIKE = ["production", "prod", "staging", ""]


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


def _set_gate(client: TestClient, settings: Settings, **update: object) -> Settings:
    """Override settings (validator bypassed) for subsequent requests."""
    changed = settings.model_copy(update=update)
    client.app.dependency_overrides[get_settings] = lambda: changed  # type: ignore[attr-defined]
    return changed


def _snapshot(session: Session) -> tuple[int, ...]:
    return tuple(
        session.scalar(select(func.count()).select_from(m)) or 0
        for m in (Person, ExternalIdentity, PlatformRole, UserSession, OAuthState, Job)
    )


def _identity(session: Session, handle: str) -> ExternalIdentity:
    return session.scalars(
        select(ExternalIdentity).where(
            ExternalIdentity.provider == PROVIDER_GITHUB,
            ExternalIdentity.provider_user_id == handle,
        )
    ).one()


def _demo_login(client: TestClient, handle: str) -> None:
    assert client.post(_LOGIN, json={"handle": handle}).status_code == 204


def _new_session(
    session: Session,
    client: TestClient,
    settings: Settings,
    person_id: object,
    *,
    created_ago: timedelta,
    expires_in: timedelta,
) -> str:
    """Insert a session by hand and put its cookies in the client."""
    token, csrf = generate_token(), generate_token()
    now = datetime.now(UTC)
    session.add(
        UserSession(
            token_hash=hash_token(token),
            person_id=person_id,
            csrf_token=csrf,
            created_at=now - created_ago,
            expires_at=now + expires_in,
        )
    )
    session.commit()
    client.cookies.clear()
    client.cookies.set(settings.session_cookie_name, token)
    client.cookies.set(settings.csrf_cookie_name, csrf)
    return token


def _backdate(session: Session, *, created_ago: timedelta, expires_in: timedelta) -> None:
    row = session.scalars(select(UserSession)).one()
    now = datetime.now(UTC)
    row.created_at = now - created_ago
    row.expires_at = now + expires_in
    session.commit()


def _real_person(session: Session, *, display: str, username: str, pid: str) -> Person:
    person = Person(display_name=display)
    session.add(person)
    session.add(
        ExternalIdentity(
            person=person, provider=PROVIDER_GITHUB, provider_user_id=pid, username=username
        )
    )
    session.commit()
    return person


def _protected_requests(client: TestClient, csrf: str, header: str):  # type: ignore[no-untyped-def]
    """Yield (label, response) for the protected endpoints under test."""
    yield "me", client.get("/api/me")
    yield "ping", client.get("/api/admin/ping")
    yield "programs", client.get("/api/admin/programs")
    yield (
        "mutation",
        client.post(
            "/api/admin/programs",
            json={"name": "Gate Program", "icon": "folder"},
            headers={header: csrf},
        ),
    )


def _anonymous_baseline(client: TestClient, csrf: str, header: str) -> dict[str, tuple]:  # type: ignore[type-arg]
    anon = TestClient(client.app)
    try:
        return {
            label: (r.status_code, r.json(), r.headers.get("www-authenticate"))
            for label, r in _protected_requests(anon, csrf, header)
        }
    finally:
        anon.close()


def _assert_all_anonymous_401(client, session, settings) -> None:  # type: ignore[no-untyped-def]
    csrf = client.cookies.get(settings.csrf_cookie_name)
    header = settings.csrf_header_name
    baseline = _anonymous_baseline(client, csrf, header)
    before = _snapshot(session)
    for label, resp in _protected_requests(client, csrf, header):
        assert resp.status_code == 401, label
        assert (resp.status_code, resp.json(), resp.headers.get("www-authenticate")) == baseline[
            label
        ]
        assert resp.json() == {"detail": "Not authenticated"}
        assert resp.headers["www-authenticate"] == "Cookie"
        assert not resp.headers.get_list("set-cookie"), label
    assert _snapshot(session) == before
    assert not session.deleted


# --- 1/2/3: gate closed, production-like, reopened --------------------------


@pytest.mark.parametrize("handle", ["admin", "user"])
def test_flag_off_rejects_existing_demo_session_then_reopen_works(
    seeded, settings, handle: str
) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _demo_login(client, handle)
    assert client.get("/api/me").status_code == 200
    _set_gate(client, settings, test_auth_enabled=False)
    _assert_all_anonymous_401(client, session, settings)
    # Reopened with the same cookie: usable again (documented limitation).
    _set_gate(client, settings, test_auth_enabled=True, environment="development")
    assert client.get("/api/me").json()["is_superadmin"] is (handle == "admin")
    admin = client.get("/api/admin/ping")
    assert admin.status_code == (200 if handle == "admin" else 403)


@pytest.mark.parametrize("environment", _PRODUCTION_LIKE)
@pytest.mark.parametrize("handle", ["admin", "user"])
def test_production_like_environment_rejects_demo_session(
    seeded, settings, environment: str, handle: str
) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _demo_login(client, handle)
    _set_gate(client, settings, test_auth_enabled=True, environment=environment)
    _assert_all_anonymous_401(client, session, settings)


# --- 4: effective eight-hour lifetime ---------------------------------------


@pytest.mark.parametrize("handle", ["admin", "user"])
def test_old_fourteen_day_demo_session_capped_at_eight_hours(seeded, settings, handle: str) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _demo_login(client, handle)
    _backdate(session, created_ago=timedelta(hours=9), expires_in=timedelta(days=13))
    before = _snapshot(session)
    assert client.get("/api/me").status_code == 401
    assert _snapshot(session) == before  # not deleted, nothing written
    _backdate(session, created_ago=timedelta(hours=7), expires_in=timedelta(days=13))
    assert client.get("/api/me").status_code == 200
    # Boundary with a safe margin on both sides (no sleeps).
    _backdate(
        session, created_ago=_EIGHT_HOURS - timedelta(minutes=2), expires_in=timedelta(days=1)
    )
    assert client.get("/api/me").status_code == 200
    _backdate(
        session, created_ago=_EIGHT_HOURS + timedelta(minutes=2), expires_in=timedelta(days=1)
    )
    assert client.get("/api/me").status_code == 401


@pytest.mark.parametrize("open_gate", [True, False])
def test_real_oauth_style_session_keeps_configured_ttl(seeded, settings, open_gate: bool) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    person = _real_person(session, display="Real", username="real", pid="777")
    _new_session(
        session,
        client,
        settings,
        person.id,
        created_ago=timedelta(hours=9),
        expires_in=timedelta(days=13),
    )
    _set_gate(client, settings, test_auth_enabled=open_gate)
    assert client.get("/api/me").status_code == 200


# --- 5: normal expiry --------------------------------------------------------


def test_expired_non_demo_session_is_401_and_deleted(seeded, settings) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    person = _real_person(session, display="Real", username="real", pid="777")
    _new_session(
        session,
        client,
        settings,
        person.id,
        created_ago=timedelta(hours=2),
        expires_in=-timedelta(minutes=1),
    )
    assert client.get("/api/me").status_code == 401
    assert session.scalar(select(func.count()).select_from(UserSession)) == 0


def test_expired_demo_session_with_gate_closed_is_401_without_deletion(seeded, settings) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _demo_login(client, "admin")
    _backdate(session, created_ago=timedelta(hours=2), expires_in=-timedelta(minutes=1))
    _set_gate(client, settings, test_auth_enabled=False)
    before = _snapshot(session)
    assert client.get("/api/me").status_code == 401
    assert _snapshot(session) == before
    assert not session.deleted


def test_expired_demo_session_with_gate_active_is_401(seeded, settings) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _demo_login(client, "admin")
    _backdate(session, created_ago=timedelta(hours=2), expires_in=-timedelta(minutes=1))
    assert client.get("/api/me").status_code == 401


# --- 6: TTL of newly issued sessions ----------------------------------------


@pytest.mark.parametrize("handle", ["admin", "user"])
def test_new_demo_session_has_eight_hour_ttl_and_cookies(seeded, settings, handle: str) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    t0 = datetime.now(UTC)
    resp = client.post(_LOGIN, json={"handle": handle})
    t1 = datetime.now(UTC)
    assert resp.status_code == 204
    row = session.scalars(select(UserSession)).one()
    assert t0 + _EIGHT_HOURS <= row.expires_at <= t1 + _EIGHT_HOURS
    # created_at is DB time (transaction start): equal to 8 h within tolerance.
    assert abs((row.expires_at - row.created_at) - _EIGHT_HOURS) < timedelta(minutes=2)
    headers = resp.headers.get_list("set-cookie")
    assert len(headers) == 2
    for header in headers:
        assert "Max-Age=28800" in header


def test_oauth_session_ttl_and_cookies_unchanged(wired, settings) -> None:  # type: ignore[no-untyped-def]
    client, session = wired
    state = (
        client.get("/api/auth/github/login", follow_redirects=False)
        .headers["location"]
        .split("state=")[1]
    )
    t0 = datetime.now(UTC)
    resp = client.get(f"/api/auth/github/callback?code=c&state={state}", follow_redirects=False)
    t1 = datetime.now(UTC)
    ttl = timedelta(seconds=settings.session_ttl_seconds)
    row = session.scalars(select(UserSession)).one()
    assert t0 + ttl <= row.expires_at <= t1 + ttl
    cookies = [
        h
        for h in resp.headers.get_list("set-cookie")
        if h.startswith((settings.session_cookie_name, settings.csrf_cookie_name))
    ]
    assert len(cookies) == 2
    for header in cookies:
        assert f"Max-Age={settings.session_ttl_seconds}" in header


# --- 7: real OAuth sessions and lookalikes unaffected ------------------------


def test_real_oauth_session_unaffected_by_closed_gate(wired, settings) -> None:  # type: ignore[no-untyped-def]
    client, session = wired
    state = (
        client.get("/api/auth/github/login", follow_redirects=False)
        .headers["location"]
        .split("state=")[1]
    )
    client.get(f"/api/auth/github/callback?code=c&state={state}", follow_redirects=False)
    for update in ({"test_auth_enabled": False}, {"test_auth_enabled": True}):
        _set_gate(client, settings, **update)
        assert client.get("/api/me").status_code == 200
    _set_gate(client, settings, test_auth_enabled=True, environment="production")
    assert client.get("/api/me").status_code == 200


def test_lookalike_person_and_person_without_github_are_unaffected(seeded, settings) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _set_gate(client, settings, test_auth_enabled=False)
    lookalike = _real_person(session, display="Demo Admin", username="demo-admin", pid="9001")
    _new_session(
        session,
        client,
        settings,
        lookalike.id,
        created_ago=timedelta(hours=20),
        expires_in=timedelta(days=1),
    )
    assert client.get("/api/me").status_code == 200
    bare = Person(display_name="No Identity")
    session.add(bare)
    session.commit()
    _new_session(
        session,
        client,
        settings,
        bare.id,
        created_ago=timedelta(hours=20),
        expires_in=timedelta(days=1),
    )
    assert client.get("/api/me").status_code == 200


# --- 8: inconsistent demo identities (fail closed) ---------------------------


def _extra_identity(session: Session, handle: str) -> None:
    session.add(
        ExternalIdentity(
            person_id=_identity(session, handle).person_id,
            provider="discord",
            provider_user_id="d1",
            username="d",
        )
    )


def _wrong_username(session: Session, handle: str) -> None:
    _identity(session, handle).username = "renamed"


def _wrong_display_name(session: Session, handle: str) -> None:
    person = session.get(Person, _identity(session, handle).person_id)
    assert person is not None
    person.display_name = "Eve"


def _admin_without_role(session: Session, handle: str) -> None:
    session.delete(session.scalars(select(PlatformRole)).one())


def _user_with_role(session: Session, handle: str) -> None:
    session.add(PlatformRole(person_id=_identity(session, handle).person_id, role=ROLE_SUPERADMIN))


@pytest.mark.parametrize(
    ("handle", "break_it"),
    [
        ("demo-user", _extra_identity),
        ("demo-admin", _extra_identity),
        ("demo-user", _wrong_username),
        ("demo-admin", _wrong_display_name),
        ("demo-admin", _admin_without_role),
        ("demo-user", _user_with_role),
    ],
)
@pytest.mark.parametrize("gate_open", [False, True])
def test_inconsistent_demo_identity_fails_closed(
    seeded, settings, handle: str, break_it, gate_open: bool
) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    break_it(session, handle)
    session.commit()
    _new_session(
        session,
        client,
        settings,
        _identity(session, handle).person_id,
        created_ago=timedelta(minutes=1),
        expires_in=timedelta(hours=1),
    )
    _set_gate(client, settings, test_auth_enabled=gate_open)
    before = _snapshot(session)
    resp = client.get("/api/me")
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Not authenticated"}
    assert resp.headers["www-authenticate"] == "Cookie"
    assert not resp.headers.get_list("set-cookie")
    assert _snapshot(session) == before
    assert not session.deleted and not session.dirty


# --- 9: statement counting ---------------------------------------------------


class _Counter:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self.statements: list[str] = []

    def _on(self, conn, cursor, statement, parameters, context, executemany):  # type: ignore[no-untyped-def]
        text = statement.strip()
        if not text.upper().startswith(("SAVEPOINT", "RELEASE", "ROLLBACK TO")):
            self.statements.append(text)

    def __enter__(self) -> _Counter:
        event.listen(self._engine, "before_cursor_execute", self._on)
        return self

    def __exit__(self, *exc: object) -> None:
        event.remove(self._engine, "before_cursor_execute", self._on)


def _request_with_cookie(settings: Settings, token: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [(b"cookie", f"{settings.session_cookie_name}={token}".encode())],
        }
    )


def test_ordinary_session_resolves_with_exactly_one_statement(
    migrated_engine, seeded, settings
) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    person = _real_person(session, display="Demo Admin", username="demo-admin", pid="9001")
    token = _new_session(
        session,
        client,
        settings,
        person.id,
        created_ago=timedelta(hours=20),
        expires_in=timedelta(days=1),
    )
    session.expunge_all()
    with _Counter(migrated_engine) as counter:
        resolved = get_current_session(_request_with_cookie(settings, token), session, settings)
    assert resolved.person_id == person.id
    assert len(counter.statements) == 1
    assert counter.statements[0].upper().startswith("SELECT")
    assert "user_sessions" in counter.statements[0]


def test_demo_session_with_gate_active_statement_budget(migrated_engine, seeded, settings) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _demo_login(client, "admin")
    token = client.cookies.get(settings.session_cookie_name)
    session.expunge_all()
    with _Counter(migrated_engine) as counter:
        get_current_session(_request_with_cookie(settings, token), session, settings)
    # 1 session+EXISTS query, then 5 read-only verification SELECTs
    # (identities, person, identities again, roles, roles again).
    assert len(counter.statements) == 6
    assert all(s.upper().startswith("SELECT") for s in counter.statements)
    assert "user_sessions" in counter.statements[0]
    assert sum("user_sessions" in s for s in counter.statements) == 1


def test_demo_session_with_gate_closed_costs_one_statement(
    migrated_engine, seeded, settings
) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _demo_login(client, "user")
    token = client.cookies.get(settings.session_cookie_name)
    closed = settings.model_copy(update={"test_auth_enabled": False})
    session.expunge_all()
    with _Counter(migrated_engine) as counter, pytest.raises(HTTPException) as exc:
        get_current_session(_request_with_cookie(closed, token), session, closed)
    assert exc.value.status_code == 401
    assert len(counter.statements) == 1


# --- 10: logout --------------------------------------------------------------


def test_logout_with_closed_gate_is_401_and_row_persists(seeded, settings) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _demo_login(client, "admin")
    csrf = client.cookies.get(settings.csrf_cookie_name)
    _set_gate(client, settings, test_auth_enabled=False)
    before = _snapshot(session)
    out = client.post("/api/auth/logout", headers={settings.csrf_header_name: csrf})
    assert out.status_code == 401
    assert not out.headers.get_list("set-cookie")
    assert _snapshot(session) == before
    assert session.scalar(select(func.count()).select_from(UserSession)) == 1


def test_logout_with_active_gate_invalidates_demo_session(seeded, settings) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _demo_login(client, "admin")
    csrf = client.cookies.get(settings.csrf_cookie_name)
    out = client.post("/api/auth/logout", headers={settings.csrf_header_name: csrf})
    assert out.status_code == 204
    assert session.scalar(select(func.count()).select_from(UserSession)) == 0
    assert client.get("/api/me").status_code == 401


# --- 11: logging --------------------------------------------------------------


def _logged(caplog) -> list[str]:  # type: ignore[no-untyped-def]
    return [r.getMessage() for r in caplog.records if r.name == "app.auth"]


def test_rejection_logs_only_fixed_events(seeded, settings, caplog) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    _demo_login(client, "admin")
    token = client.cookies.get(settings.session_cookie_name)
    csrf = client.cookies.get(settings.csrf_cookie_name)
    row = session.scalars(select(UserSession)).one()
    secrets = [token, csrf, hash_token(token), str(row.id), str(row.person_id), row.csrf_token]
    with caplog.at_level(logging.DEBUG):
        _set_gate(client, settings, test_auth_enabled=False)
        client.get("/api/me")
        _set_gate(client, settings, test_auth_enabled=True)
        _backdate(session, created_ago=timedelta(hours=9), expires_in=timedelta(days=13))
        client.get("/api/me")
        _backdate(session, created_ago=timedelta(minutes=1), expires_in=timedelta(hours=1))
        _wrong_username(session, "demo-admin")
        session.commit()
        client.get("/api/me")
    assert _logged(caplog) == [
        "demo_session_rejected reason=test_auth_inactive",
        "demo_session_rejected reason=demo_session_expired",
        "demo_session_rejected reason=demo_identity_inconsistent",
    ]
    for record in caplog.records:
        if record.name == "app.auth":
            assert record.levelno == logging.WARNING
    for secret in secrets:
        assert secret and secret not in caplog.text


def test_non_demo_and_anonymous_requests_log_nothing(seeded, settings, caplog) -> None:  # type: ignore[no-untyped-def]
    client, session = seeded
    person = _real_person(session, display="Real", username="real", pid="777")
    _new_session(
        session,
        client,
        settings,
        person.id,
        created_ago=timedelta(days=1),
        expires_in=timedelta(days=1),
    )
    with caplog.at_level(logging.DEBUG):
        assert client.get("/api/me").status_code == 200
        assert TestClient(client.app).get("/api/me").status_code == 401
    assert _logged(caplog) == []
