"""verified remediation: merge evidence, verification and audit outcomes (spec 009)

Revision ID: c9f0d2e4a6b8
Revises: a1d5e7c3f9b2
Create Date: 2026-12-16 15:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c9f0d2e4a6b8"
down_revision: str | None = "a1d5e7c3f9b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _remediation_columns() -> list[sa.Column]:
    return [
        sa.Column("simulated", sa.Boolean(), nullable=True),
        sa.Column("branch", sa.String(length=256), nullable=True),
        sa.Column("pr_state", sa.String(length=16), nullable=True),
        sa.Column("merged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("merge_commit_sha", sa.String(length=64), nullable=True),
        sa.Column("pr_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("readback", sa.JSON(), nullable=True),
        sa.Column("verification", sa.String(length=16), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_revision", sa.String(length=64), nullable=True),
        sa.Column("reconcile_error", sa.String(length=32), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    ]


# A live ``fixed`` row was recorded by a click ("Mark merged") or a settings request alone, never
# by a provider read. It keeps its evidence class but loses the pass (Constitution VIII): a PR
# becomes ``merged`` (unverified) and a settings change ``applied`` (unverified). Demo rows are
# the simulator's and are labelled as such. Mirrored in persistence.db._convert_legacy_fixed.
_LEGACY_FIXED_SQL = (
    "UPDATE remediations SET state = CASE WHEN kind = 'settings_patch' THEN 'applied' "
    "ELSE 'merged' END WHERE state = 'fixed' AND connection_id IN "
    "(SELECT id FROM connections WHERE is_demo = :f)"
)
_DEMO_SIMULATED_SQL = (
    "UPDATE remediations SET simulated = :t WHERE connection_id IN "
    "(SELECT id FROM connections WHERE is_demo = :t)"
)


def upgrade() -> None:
    for column in _remediation_columns():
        op.add_column("remediations", column)
    op.add_column("audit_log", sa.Column("check_id", sa.String(length=64), nullable=True))
    op.add_column("audit_log", sa.Column("outcome", sa.String(length=32), nullable=True))
    op.execute(sa.text(_LEGACY_FIXED_SQL).bindparams(f=False))
    op.execute(sa.text(_DEMO_SIMULATED_SQL).bindparams(t=True))


def downgrade() -> None:
    with op.batch_alter_table("audit_log") as batch_op:
        batch_op.drop_column("outcome")
        batch_op.drop_column("check_id")
    with op.batch_alter_table("remediations") as batch_op:
        for column in reversed(_remediation_columns()):
            batch_op.drop_column(column.name)
