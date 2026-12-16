"""agent fix-PR attempts (spec 012)

Revision ID: f2a9c4e7b1d3
Revises: b1c2d3e4f5a6
Create Date: 2026-12-16 21:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2a9c4e7b1d3"
down_revision: str | None = "b1c2d3e4f5a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # One new, empty table. No foreign keys: history outlives a connection's removal.
    op.create_table(
        "agent_fix_requests",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("token_id", sa.String(length=32), nullable=False),
        sa.Column("connection_id", sa.String(length=64), nullable=False),
        sa.Column("repo_id", sa.String(length=128), nullable=False),
        sa.Column("check_id", sa.String(length=64), nullable=False),
        sa.Column("plan_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pr_url", sa.String(length=512), nullable=True),
        sa.Column("pr_number", sa.Integer(), nullable=True),
        sa.Column("branch", sa.String(length=255), nullable=True),
        sa.Column("audit_id", sa.Integer(), nullable=True),
        sa.Column("detail", sa.String(length=256), nullable=True),
    )
    op.create_index(
        "ix_agent_fix_requests_token", "agent_fix_requests", ["token_id", "requested_at"]
    )
    op.create_index(
        "ix_agent_fix_requests_repo",
        "agent_fix_requests",
        ["connection_id", "repo_id", "requested_at"],
    )
    op.create_index("ix_agent_fix_requests_plan", "agent_fix_requests", ["plan_hash"])


def downgrade() -> None:
    op.drop_index("ix_agent_fix_requests_plan", table_name="agent_fix_requests")
    op.drop_index("ix_agent_fix_requests_repo", table_name="agent_fix_requests")
    op.drop_index("ix_agent_fix_requests_token", table_name="agent_fix_requests")
    op.drop_table("agent_fix_requests")
