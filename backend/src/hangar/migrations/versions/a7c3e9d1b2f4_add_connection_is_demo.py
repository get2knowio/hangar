"""add connections.is_demo (spec 003, #205)

Separates seeded demo fixtures from live connections: only demo rows are served by the
offline simulator. Existing rows with no stored credential are backfilled as demo, because
the simulator is what has been serving them — the honest label.

Revision ID: a7c3e9d1b2f4
Revises: d9e0f1a2b3c4
Create Date: 2026-12-15 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7c3e9d1b2f4"
down_revision: str | None = "d9e0f1a2b3c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "connections",
        sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute(
        sa.text(
            "UPDATE connections SET is_demo = :t WHERE credential_ciphertext IS NULL"
        ).bindparams(t=True)
    )


def downgrade() -> None:
    with op.batch_alter_table("connections") as batch_op:
        batch_op.drop_column("is_demo")
