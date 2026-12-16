"""add the evaluated revision to repo snapshots and agent verifications (issue #222)

Revision ID: a1d5e7c3f9b2
Revises: e8a6c0de4a11
Create Date: 2026-12-16 09:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a1d5e7c3f9b2"
down_revision: str | None = "e8a6c0de4a11"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Nullable, no backfill: a snapshot stored before this column existed did not record
    # which commit it read, so its revision is unknown (Constitution VIII). The next poll of
    # each repo fills it in.
    op.add_column("repos", sa.Column("observed_revision", sa.String(length=64), nullable=True))
    op.add_column(
        "agent_verifications",
        sa.Column("observed_revision", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("agent_verifications") as batch_op:
        batch_op.drop_column("observed_revision")
    with op.batch_alter_table("repos") as batch_op:
        batch_op.drop_column("observed_revision")
