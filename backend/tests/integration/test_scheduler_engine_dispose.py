"""Engine disposal versus a connection still checked out (PostgreSQL test database).

Documents why the scheduler may dispose the engine on the shutdown-timeout path:
``Engine.dispose`` does not touch connections that are checked out, so an
abandoned ``fire`` callback keeps a usable connection and returns it afterwards.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text

pytestmark = pytest.mark.integration


def test_dispose_does_not_break_a_checked_out_connection(
    test_database_url: str, migrated_engine: object
) -> None:
    engine = create_engine(test_database_url, pool_pre_ping=True, future=True)
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT 1")).scalar_one() == 1
            engine.dispose()
            # Still usable after dispose (no use-after-close of the active connection).
            assert connection.execute(text("SELECT 2")).scalar_one() == 2
            assert not connection.closed
        # Returned connections belong to the old pool, which is now closed/discarded.
        with engine.connect() as fresh:
            assert fresh.execute(text("SELECT 3")).scalar_one() == 3
    finally:
        engine.dispose()
