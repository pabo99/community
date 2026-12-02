"""Run pending data seeds.

Documented deployment command: ``make seed`` (or
``python -m app.cli.seed``). Runs every registered seed that has not yet been
recorded in ``seed_executions``. Idempotent and safe to rerun; concurrent runs
are serialized by a per-seed advisory lock. Seeds never delete business data.

Demo seeds (``DEMO_SEEDS``) run only when ``Settings.is_demo_data_allowed``
(development/test). Elsewhere they are skipped WITHOUT being recorded, so a
later run in an allowed environment still executes them.
"""

from __future__ import annotations

import sys
from collections.abc import Callable

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.engine import get_sessionmaker
from app.seeds.demo_users import DemoSeedConflictError
from app.seeds.registry import ALL_SEEDS, DEMO_SEEDS
from app.seeds.runner import run_pending


def _report(results: dict[str, bool]) -> tuple[int, int]:
    applied = [sid for sid, did in results.items() if did]
    skipped = [sid for sid, did in results.items() if not did]
    for sid in applied:
        print(f"Seed '{sid}': applied.")
    for sid in skipped:
        print(f"Seed '{sid}': already executed; skipped.")
    return len(applied), len(skipped)


def main(
    *,
    settings: Settings | None = None,
    session_factory: Callable[[], Session] | None = None,
) -> int:
    settings = settings or get_settings()
    factory = session_factory or get_sessionmaker()
    session = factory()
    n_applied = n_skipped = 0
    try:
        a, s = _report(run_pending(session, ALL_SEEDS))
        n_applied, n_skipped = n_applied + a, n_skipped + s
        if settings.is_demo_data_allowed:
            a, s = _report(run_pending(session, DEMO_SEEDS))
            n_applied, n_skipped = n_applied + a, n_skipped + s
        else:
            print("Demo seeds skipped: environment not allowed.")
    except DemoSeedConflictError:
        print("Demo seed failed: conflict with existing identities; nothing was recorded.")
        return 1
    except Exception as exc:
        print(f"Seeding failed ({type(exc).__name__}); the failing seed was not recorded.")
        return 1
    finally:
        session.close()
    print(f"Seeds complete: {n_applied} applied, {n_skipped} skipped.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
