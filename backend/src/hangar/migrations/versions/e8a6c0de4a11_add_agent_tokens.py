"""add agent tokens and agent verifications (spec 008)

Revision ID: e8a6c0de4a11
Revises: c05e7a1b9d42
Create Date: 2026-12-15 18:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e8a6c0de4a11"
down_revision: str | None = "c05e7a1b9d42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Operator-issued MCP agent tokens. Only the SHA-256 digest of a token is stored.
    op.create_table(
        "agent_tokens",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("connection_ids", sa.JSON(), nullable=False),
        sa.Column("repos", sa.JSON(), nullable=True),
        sa.Column("issued_by", sa.String(length=128), nullable=False),
        sa.Column("issuer_sub", sa.String(length=256), nullable=True),
        sa.Column("issuer_groups", sa.JSON(), nullable=True),
        sa.Column("issued_access_mode", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by", sa.String(length=128), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Bounded single-repo re-evaluations requested by agents (always connection-scoped).
    op.create_table(
        "agent_verifications",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("token_id", sa.String(length=32), nullable=False),
        sa.Column("connection_id", sa.String(length=64), nullable=False),
        sa.Column("repo_id", sa.String(length=128), nullable=False),
        sa.Column("check_ids", sa.JSON(), nullable=False),
        sa.Column("expected_revision", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=True),
        sa.Column("error_code", sa.String(length=48), nullable=True),
        sa.Column("before", sa.JSON(), nullable=False),
        sa.Column("after", sa.JSON(), nullable=True),
        sa.Column(
            "fresh_snapshot", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_agent_verifications_repo", "agent_verifications", ["connection_id", "repo_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_agent_verifications_repo", table_name="agent_verifications")
    op.drop_table("agent_verifications")
    op.drop_table("agent_tokens")
