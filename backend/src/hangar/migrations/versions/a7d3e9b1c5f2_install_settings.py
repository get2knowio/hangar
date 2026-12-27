"""install-level settings changed from inside Hangar (agent access switch)

Until now the agent channel (MCP, spec 008/016) could be opened only with the environment
variable ``HANGAR_AGENT_ACCESS``. An operator admitted to Hangar can now switch it on or off on
the Providers screen; that choice is stored here, one row per setting, and wins over the
variable unless the host operator locked it (``HANGAR_AGENT_ACCESS_LOCKED``).

The table starts EMPTY on upgrade: no row means "follow the environment variable", so an
upgraded install behaves exactly as it did before until someone flips the switch. Downgrading
drops the table and with it any choice made in Hangar; the install then follows
``HANGAR_AGENT_ACCESS`` again (the audit log keeps the history of every switch).

Revision ID: a7d3e9b1c5f2
Revises: c6d2a8e4f1b7
Create Date: 2026-12-27 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7d3e9b1c5f2"
down_revision: str | None = "c6d2a8e4f1b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "install_settings",
        sa.Column("key", sa.String(length=64), primary_key=True),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(length=128), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("install_settings")
