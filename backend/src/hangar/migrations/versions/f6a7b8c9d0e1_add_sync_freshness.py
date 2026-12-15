"""add sync freshness: attempts, per-repo errors, provider ids, webhook ordering (spec 006)

Revision ID: f6a7b8c9d0e1
Revises: c05e7a1b9d42
Create Date: 2026-12-15 18:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f6a7b8c9d0e1"
down_revision: str | None = "c05e7a1b9d42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # All nullable, no backfill: absent means "not recorded yet", never a guessed value
    # (Constitution VIII). The first attempt after the upgrade fills them in.
    op.add_column(
        "connections", sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("connections", sa.Column("last_attempt", sa.JSON(), nullable=True))
    op.add_column(
        "repos", sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("repos", sa.Column("sync_error", sa.String(length=32), nullable=True))
    op.add_column("repos", sa.Column("provider_repo_id", sa.String(length=64), nullable=True))
    op.add_column("repos", sa.Column("event_state", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("repos") as batch_op:
        batch_op.drop_column("event_state")
        batch_op.drop_column("provider_repo_id")
        batch_op.drop_column("sync_error")
        batch_op.drop_column("last_attempt_at")
    with op.batch_alter_table("connections") as batch_op:
        batch_op.drop_column("last_attempt")
        batch_op.drop_column("last_attempt_at")
