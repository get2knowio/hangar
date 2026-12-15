"""add repo evaluated checks and unknown reasons (spec 004, #204)

Revision ID: c05e7a1b9d42
Revises: d9e0f1a2b3c4
Create Date: 2026-12-15 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c05e7a1b9d42"
down_revision: str | None = "d9e0f1a2b3c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Check ids the detector evaluated in the snapshot. NULL on existing rows on purpose: a
    # backfill could only guess, so legacy rows read as "nothing evaluated" until the next
    # sync rewrites them (no pass by omission).
    op.add_column("repos", sa.Column("evaluated", sa.JSON(), nullable=True))
    # {check_id: reason} for each unknown check.
    op.add_column("repos", sa.Column("unknown_reasons", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("repos") as batch_op:
        batch_op.drop_column("unknown_reasons")
        batch_op.drop_column("evaluated")
