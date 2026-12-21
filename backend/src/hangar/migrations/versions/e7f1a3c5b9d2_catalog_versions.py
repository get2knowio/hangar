"""catalog versions, per-repo acceptance and score-set history (#263)

Adds what versioning the check catalog needs:

- ``policy.catalog_version`` — the catalog version the policy was last reviewed against.
  Nullable with no backfill: a policy stored before this column reads as version 1, the first
  versioned catalog. Its existing entries keep their state; a catalog check it has no entry
  for is in preview (evaluated and shown, not scored) — never silently enabled or hidden.
- ``repos.accepted_checks`` — preview checks an operator accepted into one repo's score.
  Empty for every existing repo: nothing is accepted on upgrade (Constitution II).
- ``repos.check_details`` — repo-specific evidence a detector recorded; filled by the next
  sync, empty until then (nothing is inferred from old snapshots).
- ``score_set_events`` — one new, empty, append-only table: each change to a scored check set
  and its annotation (e.g. ``+1 check (readme_badges)``). No foreign keys: history outlives a
  connection's removal.

Revision ID: e7f1a3c5b9d2
Revises: d4c1e8a7f3b6
Create Date: 2026-12-21 06:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e7f1a3c5b9d2"
down_revision: str | None = "d4c1e8a7f3b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("policy", sa.Column("catalog_version", sa.Integer(), nullable=True))
    op.add_column("repos", sa.Column("accepted_checks", sa.JSON(), nullable=True))
    op.add_column("repos", sa.Column("check_details", sa.JSON(), nullable=True))
    op.create_table(
        "score_set_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("policy_id", sa.String(length=64), nullable=True),
        sa.Column("connection_id", sa.String(length=64), nullable=True),
        sa.Column("repo_id", sa.String(length=128), nullable=True),
        sa.Column("added", sa.JSON(), nullable=False),
        sa.Column("removed", sa.JSON(), nullable=False),
        sa.Column("catalog_version_before", sa.Integer(), nullable=True),
        sa.Column("catalog_version_after", sa.Integer(), nullable=True),
        sa.Column("annotation", sa.String(length=512), nullable=False),
    )
    op.create_index("ix_score_set_events_repo", "score_set_events", ["connection_id", "repo_id"])


def downgrade() -> None:
    op.drop_index("ix_score_set_events_repo", table_name="score_set_events")
    op.drop_table("score_set_events")
    with op.batch_alter_table("repos") as batch_op:
        batch_op.drop_column("check_details")
        batch_op.drop_column("accepted_checks")
    with op.batch_alter_table("policy") as batch_op:
        batch_op.drop_column("catalog_version")
