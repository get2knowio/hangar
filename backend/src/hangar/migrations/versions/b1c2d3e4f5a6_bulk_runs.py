"""bulk remediation runs and their per-target history (spec 011)

Revision ID: b1c2d3e4f5a6
Revises: c9f0d2e4a6b8
Create Date: 2026-12-16 18:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b1c2d3e4f5a6"
down_revision: str | None = "c9f0d2e4a6b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Two new, empty tables. No foreign key to connections: bulk history outlives a
    # connection's removal, as the audit log does.
    op.create_table(
        "bulk_runs",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("check_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("connection_ids", sa.JSON(), nullable=True),
        sa.Column("requested_targets", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("planned_by", sa.String(length=128), nullable=False),
        sa.Column("confirmed_by", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_owner", sa.String(length=32), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "bulk_targets",
        sa.Column("run_id", sa.String(length=32), primary_key=True),
        sa.Column("seq", sa.Integer(), primary_key=True),
        sa.Column("connection_id", sa.String(length=64), nullable=False),
        sa.Column("connection_label", sa.String(length=128), nullable=False),
        sa.Column("repo_id", sa.String(length=128), nullable=False),
        sa.Column("disposition", sa.String(length=16), nullable=False),
        sa.Column("exclusion_reason", sa.String(length=32), nullable=True),
        sa.Column("plan", sa.JSON(), nullable=True),
        sa.Column("plan_digest", sa.String(length=80), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("outcome", sa.String(length=32), nullable=True),
        sa.Column("pr_url", sa.String(length=512), nullable=True),
        sa.Column("deep_link_url", sa.String(length=512), nullable=True),
        sa.Column("audit_id", sa.Integer(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("actor", sa.String(length=128), nullable=True),
        sa.Column("detail", sa.String(length=256), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_bulk_targets_repo", "bulk_targets", ["connection_id", "repo_id"])


def downgrade() -> None:
    op.drop_index("ix_bulk_targets_repo", table_name="bulk_targets")
    op.drop_table("bulk_targets")
    op.drop_table("bulk_runs")
