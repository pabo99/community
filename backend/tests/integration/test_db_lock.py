"""Tests for the shared test-database lock protocol (see ``_db_lock``)."""

from __future__ import annotations

import os
from urllib.parse import urlsplit

import pytest
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.pool import NullPool

from tests.integration._db_lock import (
    DEFAULT_TIMEOUT_SECONDS,
    LOCK_KEY,
    LOCK_NAMESPACE,
    TIMEOUT_ENV_VAR,
    SharedTestDatabaseLockTimeout,
    advisory_session_lock,
    parse_timeout_seconds,
)

# Test-only key that no real session ever takes.
_OTHER_KEY = 987654


def _try_lock(url: str, key: int, hold: bool = False):  # type: ignore[no-untyped-def]
    engine = create_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        got = conn.execute(
            text("SELECT pg_try_advisory_lock(:ns, :k)"), {"ns": LOCK_NAMESPACE, "k": key}
        ).scalar_one()
        if got:
            conn.execute(
                text("SELECT pg_advisory_unlock(:ns, :k)"), {"ns": LOCK_NAMESPACE, "k": key}
            )
    engine.dispose()
    return got


def test_fixture_holds_lock_against_independent_connection(
    shared_test_database_lock: Connection, test_database_url: str
) -> None:
    assert _try_lock(test_database_url, LOCK_KEY) is False


def test_lock_is_on_test_database_and_visible_in_pg_locks(
    shared_test_database_lock: Connection, test_database_url: str
) -> None:
    conn = shared_test_database_lock
    current = conn.execute(text("SELECT current_database()")).scalar_one()
    assert current == urlsplit(test_database_url).path.lstrip("/")
    dev_url = os.environ.get("DATABASE_URL")
    # DATABASE_URL is repointed by migrated_engine; only compare when distinct.
    if dev_url and dev_url != test_database_url:
        assert current != urlsplit(dev_url).path.lstrip("/")
    row = conn.execute(
        text(
            "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
            "WHERE l.locktype = 'advisory' AND l.granted AND d.datname = :db "
            "AND l.classid = :ns AND l.objid = :k AND l.pid = pg_backend_pid()"
        ),
        {"db": current, "ns": LOCK_NAMESPACE, "k": LOCK_KEY},
    ).scalar_one()
    assert row == 1


def test_helper_times_out_with_clear_message_without_credentials(
    shared_test_database_lock: Connection, test_database_url: str
) -> None:
    with advisory_session_lock(test_database_url, key=_OTHER_KEY, timeout_seconds=30):
        with pytest.raises(SharedTestDatabaseLockTimeout) as info:
            with advisory_session_lock(test_database_url, key=_OTHER_KEY, timeout_seconds=0.2):
                pytest.fail("lock must not be acquired")
    message = str(info.value)
    assert "Another pytest session holds the shared test database lock" in message
    assert TIMEOUT_ENV_VAR in message
    assert "postgresql" not in message
    password = urlsplit(test_database_url).password
    if password:
        assert password not in message


def test_lock_released_when_setup_fails_after_acquisition(test_database_url: str) -> None:
    def boom(_conn: Connection) -> None:
        raise RuntimeError("injected setup failure")

    with pytest.raises(RuntimeError, match="injected"):
        with advisory_session_lock(test_database_url, key=_OTHER_KEY, after_acquire=boom):
            pytest.fail("must not reach body")
    assert _try_lock(test_database_url, _OTHER_KEY) is True


def test_lock_released_after_normal_exit(test_database_url: str) -> None:
    with advisory_session_lock(test_database_url, key=_OTHER_KEY):
        assert _try_lock(test_database_url, _OTHER_KEY) is False
    assert _try_lock(test_database_url, _OTHER_KEY) is True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, DEFAULT_TIMEOUT_SECONDS), ("", DEFAULT_TIMEOUT_SECONDS), ("12", 12.0), ("0.5", 0.5)],
)
def test_timeout_parsing_valid(raw: str | None, expected: float) -> None:
    assert parse_timeout_seconds(raw) == expected


@pytest.mark.parametrize("raw", ["0", "-1", "abc", "nan", "inf"])
def test_timeout_parsing_invalid(raw: str) -> None:
    with pytest.raises(ValueError, match=TIMEOUT_ENV_VAR):
        parse_timeout_seconds(raw)
