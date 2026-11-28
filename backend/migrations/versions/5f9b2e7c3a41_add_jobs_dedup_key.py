"""add jobs dedup_key

Adds the nullable ``jobs.dedup_key`` column used for idempotent enqueue
(``JobQueue.enqueue_once``, milestone-1 M1-12a). The scheduler (M1-12b+) needs
to enqueue one job per logical schedule slot even when several producers race
or a producer restarts; the unique key makes that a database guarantee.

Schema notes:
- ``dedup_key`` is nullable with no default. Ordinary ``enqueue()`` leaves it
  NULL; PostgreSQL allows many NULLs under a UNIQUE constraint, so existing and
  future non-deduplicated jobs are unaffected. It is a plain named UNIQUE
  constraint (not a partial index) so ``ON CONFLICT ON CONSTRAINT`` can target it.
- ``ck_jobs_dedup_key_valid`` bounds the key to 1..128 characters.
- The uniqueness guarantee holds only while the row carrying the key is
  retained. Retention/cleanup of old jobs is out of scope here; if rows are
  ever purged, the same key could be enqueued again.
- Downgrade DISCARDS all stored dedup keys (the column is dropped); the jobs
  themselves are preserved.

Reviewed against app.models metadata; the two agree exactly.

Revision ID: 5f9b2e7c3a41
Revises: 4e8a1d6b9f32
Create Date: 2026-10-18 00:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5f9b2e7c3a41"
down_revision: str | None = "4e8a1d6b9f32"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("dedup_key", sa.String(length=128), nullable=True))
    op.create_unique_constraint(op.f("uq_jobs_dedup_key"), "jobs", ["dedup_key"])
    op.create_check_constraint(
        op.f("ck_jobs_dedup_key_valid"),
        "jobs",
        "dedup_key IS NULL OR (length(dedup_key) BETWEEN 1 AND 128)",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_jobs_dedup_key_valid"), "jobs", type_="check")
    op.drop_constraint(op.f("uq_jobs_dedup_key"), "jobs", type_="unique")
    op.drop_column("jobs", "dedup_key")
