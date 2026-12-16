"""add connections.credential_rejected_at (#210)

Records when the provider was first seen refusing a connection's stored credential, so the
connection reports a ``rejected`` credential state rather than ``ok`` while its token or App
key still decrypts. Nullable with no backfill: an existing connection has no recorded
rejection until a sync observes one (honest state — nothing is inferred from old attempts).

Revision ID: d4c1e8a7f3b6
Revises: f2a9c4e7b1d3
Create Date: 2026-12-16 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d4c1e8a7f3b6"
down_revision: str | None = "f2a9c4e7b1d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "connections",
        sa.Column("credential_rejected_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("connections") as batch_op:
        batch_op.drop_column("credential_rejected_at")
