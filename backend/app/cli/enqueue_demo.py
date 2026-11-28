"""Enqueue a deterministic demo job.

Documented command: ``make demo-job scenario=success|flaky|always_fail`` (or
``python -m app.cli.enqueue_demo --scenario ...``). Uses the shared job
definitions and ``JobQueue``; the worker executes the job.

Exit codes: ``0`` enqueued, ``1`` database error (fixed message), ``2`` invalid
arguments or a job rejected by queue validation. Prints one line with the job id,
type, status and max attempts only; settings, URLs and credentials are never
printed.
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.jobs.definitions import register_job_definitions
from app.jobs.demo import DEMO_JOB_TYPE, DemoScenario
from app.services.jobs.errors import JobError
from app.services.jobs.queue import JobQueue

MAX_DELAY_SECONDS = 3600.0
_DEFAULT_MAX_ATTEMPTS = {
    DemoScenario.SUCCESS: 1,
    DemoScenario.FLAKY: 3,
    DemoScenario.ALWAYS_FAIL: 3,
}


def _int_range(low: int, high: int) -> Callable[[str], int]:
    def parse(value: str) -> int:
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError("must be an integer") from None
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
        return number

    return parse


def _delay_seconds(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number") from None
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("must be finite and non-negative")
    if number > MAX_DELAY_SECONDS:
        raise argparse.ArgumentTypeError(f"must be at most {int(MAX_DELAY_SECONDS)}")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.enqueue_demo", description="Enqueue a deterministic demo job."
    )
    parser.add_argument("--scenario", required=True, choices=[s.value for s in DemoScenario])
    parser.add_argument(
        "--succeed-on-attempt",
        type=_int_range(1, 10),
        default=2,
        help="flaky only: first attempt that succeeds (1..10, default 2)",
    )
    parser.add_argument(
        "--max-attempts",
        type=_int_range(1, 10),
        default=None,
        help="1..10 (default: 1 for success, 3 otherwise)",
    )
    parser.add_argument(
        "--delay-seconds",
        type=_delay_seconds,
        default=0.0,
        help="delay before the job becomes eligible (0..3600, default 0)",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    session_factory: Callable[[], Session] | None = None,
) -> int:
    args = build_parser().parse_args(argv)  # exits with 2 on invalid input
    scenario = DemoScenario(args.scenario)
    max_attempts: int = (
        args.max_attempts if args.max_attempts is not None else _DEFAULT_MAX_ATTEMPTS[scenario]
    )
    run_at = datetime.now(UTC) + timedelta(seconds=args.delay_seconds)

    # Explicit shared registration (never at import time).
    register_job_definitions()
    if session_factory is None:
        from app.db.engine import get_sessionmaker

        session_factory = get_sessionmaker()

    payload = {"scenario": scenario.value, "succeed_on_attempt": args.succeed_on_attempt}
    try:
        with session_factory() as session:
            job = JobQueue(session).enqueue(
                DEMO_JOB_TYPE, payload, max_attempts=max_attempts, run_at=run_at
            )
            line = (
                f"job_id={job.id} job_type={job.job_type} status={job.status} "
                f"max_attempts={job.max_attempts}"
            )
    except JobError:
        print("Job rejected: type or payload not accepted by the queue", file=sys.stderr)
        return 2
    except SQLAlchemyError:
        print("Database error: could not enqueue demo job", file=sys.stderr)
        return 1
    print(line)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
