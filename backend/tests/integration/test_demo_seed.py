"""Integration tests for the environment-restricted demo users seed (M1-13a)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from app.cli import seed as seed_cli
from app.config import Settings
from app.models.edition import Edition
from app.models.external_identity import PROVIDER_GITHUB, ExternalIdentity
from app.models.job import Job
from app.models.person import Person
from app.models.platform_role import ROLE_SUPERADMIN, PlatformRole
from app.models.program import Program
from app.models.seed_execution import SeedExecution
from app.models.session import OAuthState, UserSession
from app.seeds import demo_users
from app.seeds.demo_users import (
    DEMO_USERS_SEED,
    DemoSeedConflictError,
    DemoSeedNotAllowedError,
)
from app.seeds.registry import ALL_SEEDS, DEMO_SEEDS
from app.seeds.runner import run_seed
from app.seeds.standard_catalog import STANDARD_CATALOG_SEED
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

pytestmark = pytest.mark.integration

_DB = "postgresql+psycopg://u:SENTINEL_SECRET@dbhost:5432/x"


def _settings(environment: str) -> Settings:
    return Settings(database_url=_DB, environment=environment)


@pytest.fixture(autouse=True)
def _allowed_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(demo_users, "get_settings", lambda: _settings("development"))


@pytest.fixture
def db_session(migrated_engine: Engine) -> Iterator[Session]:
    connection = migrated_engine.connect()
    transaction = connection.begin()
    session = Session(
        bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
    )
    try:
        yield session
    finally:
        session.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()


def _count(session: Session, model: type) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


def _identity(session: Session, handle: str) -> ExternalIdentity | None:
    return session.scalars(
        select(ExternalIdentity).where(
            ExternalIdentity.provider == PROVIDER_GITHUB,
            ExternalIdentity.provider_user_id == handle,
        )
    ).one_or_none()


def _recorded(session: Session) -> bool:
    return (
        session.scalars(
            select(SeedExecution).where(SeedExecution.seed_id == "demo_users_v1")
        ).one_or_none()
        is not None
    )


def _snapshot(session: Session) -> dict[str, int]:
    return {m.__name__: _count(session, m) for m in (Person, ExternalIdentity, PlatformRole)}


def _unrelated_person(
    session: Session, handle: str, *, username: str, display: str = "Other", extra: bool = False
) -> Person:
    person = Person(display_name=display)
    session.add(person)
    session.add(
        ExternalIdentity(
            person=person, provider=PROVIDER_GITHUB, provider_user_id=handle, username=username
        )
    )
    if extra:
        session.add(
            ExternalIdentity(person=person, provider="discord", provider_user_id="d1", username="d")
        )
    # Commit (releases the savepoint) so a runner rollback keeps this fixture.
    session.commit()
    return person


# --- registry ------------------------------------------------------------


def test_registry_keeps_standard_catalog_and_separates_demo() -> None:
    assert [s.seed_id for s in ALL_SEEDS] == ["standard_catalog_v1"]
    assert [s.seed_id for s in DEMO_SEEDS] == ["demo_users_v1"]
    assert DEMO_USERS_SEED.seed_id == "demo_users_v1"


# --- deterministic creation ----------------------------------------------


def test_creates_deterministic_users(db_session: Session) -> None:
    before_jobs = _count(db_session, Job)
    assert run_seed(db_session, DEMO_USERS_SEED) is True

    assert _count(db_session, Person) == 2
    assert _count(db_session, ExternalIdentity) == 2
    assert _count(db_session, PlatformRole) == 1
    verified = datetime(2026, 1, 1, tzinfo=UTC)
    for handle, name in (("demo-admin", "Demo Admin"), ("demo-user", "Demo User")):
        identity = _identity(db_session, handle)
        assert identity is not None
        assert identity.username == handle
        assert identity.verified_at == verified
        person = db_session.get(Person, identity.person_id)
        assert person is not None
        assert person.display_name == name
    admin = _identity(db_session, "demo-admin")
    user = _identity(db_session, "demo-user")
    assert admin is not None and user is not None
    roles = db_session.scalars(select(PlatformRole)).all()
    assert [(r.person_id, r.role) for r in roles] == [(admin.person_id, ROLE_SUPERADMIN)]
    assert admin.person_id != user.person_id
    assert _recorded(db_session)
    # Nothing else is created.
    for model in (UserSession, OAuthState, Program, Edition):
        assert _count(db_session, model) == 0
    assert _count(db_session, Job) == before_jobs


def test_ids_are_deterministic(db_session: Session) -> None:
    run_seed(db_session, DEMO_USERS_SEED)
    admin = _identity(db_session, "demo-admin")
    assert admin is not None
    assert admin.person_id == demo_users.DEMO_ADMIN.person_id
    assert admin.id == demo_users.DEMO_ADMIN.identity_id


def test_second_run_is_noop(db_session: Session) -> None:
    run_seed(db_session, DEMO_USERS_SEED)
    snapshot = _snapshot(db_session)
    assert run_seed(db_session, DEMO_USERS_SEED) is False
    assert _snapshot(db_session) == snapshot
    assert _count(db_session, SeedExecution) == 1


def test_deleted_demo_person_is_not_recreated(db_session: Session) -> None:
    run_seed(db_session, DEMO_USERS_SEED)
    user = _identity(db_session, "demo-user")
    assert user is not None
    db_session.delete(db_session.get(Person, user.person_id))
    db_session.flush()
    assert run_seed(db_session, DEMO_USERS_SEED) is False
    assert _identity(db_session, "demo-user") is None


# --- environment restriction ---------------------------------------------


@pytest.mark.parametrize("environment", ["production", "prod", "staging", "", "weird"])
def test_disallowed_environment_writes_nothing_and_is_not_recorded(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    monkeypatch.setattr(demo_users, "get_settings", lambda: _settings(environment))
    with pytest.raises(DemoSeedNotAllowedError):
        run_seed(db_session, DEMO_USERS_SEED)
    assert _snapshot(db_session) == {"Person": 0, "ExternalIdentity": 0, "PlatformRole": 0}
    assert not _recorded(db_session)


def test_skip_then_run_in_allowed_environment(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(demo_users, "get_settings", lambda: _settings("production"))
    assert seed_cli.main(settings=_settings("production"), session_factory=lambda: db_session) == 0
    assert not _recorded(db_session)
    monkeypatch.setattr(demo_users, "get_settings", lambda: _settings("development"))
    assert seed_cli.main(settings=_settings("development"), session_factory=lambda: db_session) == 0
    assert _recorded(db_session)
    assert _count(db_session, Person) == 2


# --- collisions ------------------------------------------------------------


def test_real_github_identity_with_superadmin_is_untouched(db_session: Session) -> None:
    person = _unrelated_person(db_session, "12345", username="realuser")
    db_session.add(PlatformRole(person_id=person.id, role=ROLE_SUPERADMIN))
    db_session.flush()
    run_seed(db_session, DEMO_USERS_SEED)
    assert _count(db_session, Person) == 3
    assert _count(db_session, PlatformRole) == 2
    real = _identity(db_session, "12345")
    assert real is not None and real.username == "realuser" and real.person_id == person.id
    assert db_session.get(Person, person.id).display_name == "Other"  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"username": "someone"},  # different username
        {"username": "demo-admin", "extra": True},  # extra identity on person
        {"username": "demo-admin", "display": "Mallory"},  # different display name
    ],
)
def test_existing_demo_admin_id_owned_by_other_person_conflicts(
    db_session: Session, kwargs: dict[str, object]
) -> None:
    other = _unrelated_person(db_session, "demo-admin", **kwargs)  # type: ignore[arg-type]
    before = _snapshot(db_session)
    with pytest.raises(DemoSeedConflictError):
        run_seed(db_session, DEMO_USERS_SEED)
    assert _snapshot(db_session) == before
    assert (
        db_session.scalars(select(PlatformRole).where(PlatformRole.person_id == other.id)).first()
        is None
    )
    assert not _recorded(db_session)
    assert _identity(db_session, "demo-user") is None


def test_demo_user_identity_with_role_conflicts(db_session: Session) -> None:
    person = _unrelated_person(db_session, "demo-user", username="demo-user", display="Demo User")
    db_session.add(PlatformRole(person_id=person.id, role=ROLE_SUPERADMIN))
    db_session.commit()
    before = _snapshot(db_session)
    with pytest.raises(DemoSeedConflictError):
        run_seed(db_session, DEMO_USERS_SEED)
    assert _snapshot(db_session) == before
    assert _identity(db_session, "demo-admin") is None
    assert not _recorded(db_session)


def test_demo_username_under_another_provider_id_conflicts(db_session: Session) -> None:
    _unrelated_person(db_session, "999", username="demo-admin")
    before = _snapshot(db_session)
    with pytest.raises(DemoSeedConflictError):
        run_seed(db_session, DEMO_USERS_SEED)
    assert _snapshot(db_session) == before
    assert not _recorded(db_session)


def test_exact_match_existing_identity_is_adopted(db_session: Session) -> None:
    person = _unrelated_person(
        db_session, "demo-admin", username="demo-admin", display="Demo Admin"
    )
    run_seed(db_session, DEMO_USERS_SEED)
    assert _count(db_session, Person) == 2
    assert _count(db_session, ExternalIdentity) == 2
    admin = _identity(db_session, "demo-admin")
    assert admin is not None and admin.person_id == person.id
    roles = db_session.scalars(select(PlatformRole)).all()
    assert [r.person_id for r in roles] == [person.id]
    assert _recorded(db_session)


def test_bootstrap_admins_ignores_demo_identities(db_session: Session) -> None:
    from app.cli.bootstrap_admins import bootstrap_admins

    run_seed(db_session, DEMO_USERS_SEED)
    before = _count(db_session, PlatformRole)
    granted = bootstrap_admins(db_session, ["12345"], log=lambda _m: None)
    assert granted == 0
    assert _count(db_session, PlatformRole) == before


# --- preservation ------------------------------------------------------------


def test_preserves_existing_data(db_session: Session) -> None:
    run_seed(db_session, STANDARD_CATALOG_SEED)
    person = _unrelated_person(db_session, "777", username="real")
    db_session.add(PlatformRole(person_id=person.id, role=ROLE_SUPERADMIN))
    job = Job(job_type="demo", payload={})
    db_session.add(job)
    db_session.flush()

    def cols(model: type) -> list[tuple[object, ...]]:
        table = model.__table__  # type: ignore[attr-defined]
        rows = db_session.execute(select(table).order_by(table.c.id)).all()
        return [tuple(r) for r in rows]

    models = (Program, Edition, Person, ExternalIdentity, PlatformRole, Job)
    before = {m.__name__: cols(m) for m in models}
    run_seed(db_session, DEMO_USERS_SEED)
    for m in models:
        after = cols(m)
        assert all(row in after for row in before[m.__name__])
    assert _count(db_session, Job) == 1
    assert _count(db_session, Program) == 4
    assert _count(db_session, Edition) == 6


# --- CLI -----------------------------------------------------------------


def test_cli_allowed_runs_both_groups(
    db_session: Session, capsys: pytest.CaptureFixture[str]
) -> None:
    code = seed_cli.main(settings=_settings("test"), session_factory=lambda: db_session)
    out = capsys.readouterr().out
    assert code == 0
    assert "standard_catalog_v1" in out and "demo_users_v1" in out
    assert "SENTINEL_SECRET" not in out and "dbhost" not in out
    assert _count(db_session, Program) == 4
    assert _count(db_session, Person) == 2


def test_cli_disallowed_skips_demo(db_session: Session, capsys: pytest.CaptureFixture[str]) -> None:
    code = seed_cli.main(settings=_settings("production"), session_factory=lambda: db_session)
    out = capsys.readouterr().out
    assert code == 0
    assert "Demo seeds skipped: environment not allowed." in out
    assert "demo_users_v1" not in out.replace("Demo seeds skipped", "")
    assert not _recorded(db_session)
    assert _count(db_session, Person) == 0
    assert _count(db_session, Program) == 4  # standard catalog still ran


def test_cli_conflict_is_nonzero_with_fixed_message(
    db_session: Session, capsys: pytest.CaptureFixture[str]
) -> None:
    _unrelated_person(db_session, "demo-admin", username="x")
    code = seed_cli.main(settings=_settings("development"), session_factory=lambda: db_session)
    out = capsys.readouterr().out
    assert code != 0
    assert "conflict" in out
    assert "SENTINEL_SECRET" not in out
    assert not _recorded(db_session)
    assert _identity(db_session, "demo-user") is None
