"""Unit tests for the seed CLI (no database)."""

from __future__ import annotations

import subprocess
import sys

import pytest
from app.cli import seed as seed_cli
from app.config import Settings


def test_import_creates_no_engine() -> None:
    code = (
        "import app.cli.seed\n"
        "from app.db.engine import get_engine, get_sessionmaker\n"
        "assert get_engine.cache_info().currsize == 0\n"
        "assert get_sessionmaker.cache_info().currsize == 0\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_unexpected_failure_is_nonzero_with_fixed_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class _Session:
        closed = False

        def close(self) -> None:
            self.closed = True

    session = _Session()

    def boom(*_a: object, **_k: object) -> dict[str, bool]:
        raise RuntimeError("postgresql://u:SENTINEL_SECRET@h/db")

    monkeypatch.setattr(seed_cli, "run_pending", boom)
    settings = Settings(database_url="postgresql+psycopg://u:p@h/db", environment="production")
    code = seed_cli.main(settings=settings, session_factory=lambda: session)  # type: ignore[arg-type,return-value]
    out = capsys.readouterr().out
    assert code == 1
    assert "SENTINEL_SECRET" not in out
    assert session.closed
