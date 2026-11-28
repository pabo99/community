"""Cross-process serialization of pytest sessions on the shared test database.

All integration tests mutate one shared PostgreSQL test database (global
``DELETE FROM jobs``, workers claiming any eligible job, a throwaway database
for migration tests). Two concurrent pytest sessions therefore corrupt each
other. Each session holds a PostgreSQL *session-level* advisory lock, on a
dedicated connection to the test database, for its whole duration.

Advisory locks are database-local, so the lock is exclusive per test database.
If the holder's process dies, the connection drops and PostgreSQL releases the
lock automatically.

Error messages never include database URLs or credentials.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

# Two-int advisory lock key (same style as the seed runner's namespace).
# Distinct from the seed namespace (0x5EED) so they never collide.
LOCK_NAMESPACE = 0x7E57
LOCK_KEY = 1

TIMEOUT_ENV_VAR = "TEST_DATABASE_LOCK_TIMEOUT_SECONDS"
DEFAULT_TIMEOUT_SECONDS = 300.0

_LOCK_NOT_AVAILABLE = "55P03"


class SharedTestDatabaseLockTimeout(RuntimeError):
    """Another session held the lock for longer than the allowed wait."""

    def __init__(self, waited_seconds: float) -> None:
        super().__init__(
            f"Another pytest session holds the shared test database lock; "
            f"waited {waited_seconds:.1f}s. Integration test sessions run one "
            f"at a time against the same test database. Wait for the other "
            f"session to finish (or stop it), or raise {TIMEOUT_ENV_VAR}."
        )
        self.waited_seconds = waited_seconds


def parse_timeout_seconds(raw: str | None) -> float:
    """Parse the lock timeout; None/empty means the default. Must be positive."""
    if raw is None or raw.strip() == "":
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{TIMEOUT_ENV_VAR} must be a number of seconds") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{TIMEOUT_ENV_VAR} must be a positive, finite number")
    return value


def timeout_from_env() -> float:
    return parse_timeout_seconds(os.environ.get(TIMEOUT_ENV_VAR))


@contextmanager
def advisory_session_lock(
    url: str,
    *,
    namespace: int = LOCK_NAMESPACE,
    key: int = LOCK_KEY,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    after_acquire: Callable[[Connection], None] | None = None,
) -> Iterator[Connection]:
    """Hold a session-level advisory lock on a dedicated connection.

    The wait is bounded DB-side with ``lock_timeout``. ``after_acquire`` is a
    hook (used to inject setup failures in tests) run while holding the lock;
    release and cleanup happen in ``finally`` regardless of what fails.
    """
    engine = create_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT", future=True)
    connection: Connection | None = None
    acquired = False
    try:
        connection = engine.connect()
        timeout_ms = max(1, int(timeout_seconds * 1000))
        connection.execute(text(f"SET lock_timeout = {timeout_ms}"))
        started = time.monotonic()
        try:
            connection.execute(
                text("SELECT pg_advisory_lock(:ns, :key)"),
                {"ns": namespace, "key": key},
            )
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == _LOCK_NOT_AVAILABLE:
                raise SharedTestDatabaseLockTimeout(time.monotonic() - started) from None
            raise
        acquired = True
        connection.execute(text("SET lock_timeout = 0"))
        if after_acquire is not None:
            after_acquire(connection)
        yield connection
    finally:
        try:
            if connection is not None and acquired:
                connection.execute(
                    text("SELECT pg_advisory_unlock(:ns, :key)"),
                    {"ns": namespace, "key": key},
                )
        finally:
            if connection is not None:
                connection.close()
            engine.dispose()
