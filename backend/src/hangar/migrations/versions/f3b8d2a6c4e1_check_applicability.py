"""check applicability: repository facts, operator overrides, upgrade announcement (spec 018)

Adds what check applicability needs:

- ``repos.traits`` — the repository facts an adapter observed at the snapshot (has a
  Dockerfile, has CI workflows, publishes releases, has a package manifest, owned by an
  organization). Nullable with no backfill: a snapshot stored before this column has no facts,
  so its applicability cannot be decided and its score reads ``awaiting_evaluation`` until the
  next sync — never a figure computed without applicability (Constitution VIII).
- ``repos.applicability_overrides`` — an operator's per-check applicability decisions. Empty for
  every existing repo: nothing is overridden on upgrade (Constitution II).

The applicability rules themselves are catalog data, and they take effect on upgrade (a
vacuous pass is a fabricated pass). So that the change in every repository's figure reads as a
rule change rather than repositories getting worse, an install that already holds a policy gets
ONE install-scope ``score_set_events`` entry naming the rules introduced. A fresh install's
chain runs before its policy is seeded, so it gets none. The entry is dated when the rules
entered the catalog (a constant), so upgrading the same database twice gives identical results.

The pre-Alembic reconcile path mirrors the announcement (``persistence/db.py``).

Revision ID: f3b8d2a6c4e1
Revises: e7f1a3c5b9d2
Create Date: 2026-12-22 06:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f3b8d2a6c4e1"
down_revision: str | None = "e7f1a3c5b9d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ANNOUNCEMENT = (
    "Applicability rules introduced: pinned_deps, actions_pinned_sha, dangerous_workflow, "
    "release_health, signed_releases, lockfile, two_fa now count only where they apply"
)
ANNOUNCED_AT = datetime(2026, 12, 22, tzinfo=UTC)
ACTOR = "hangar upgrade"


def upgrade() -> None:
    op.add_column("repos", sa.Column("traits", sa.JSON(), nullable=True))
    op.add_column("repos", sa.Column("applicability_overrides", sa.JSON(), nullable=True))
    bind = op.get_bind()
    has_policy = bind.execute(sa.text("SELECT count(*) FROM policy")).scalar_one() > 0
    already: int = bind.execute(
        sa.text("SELECT count(*) FROM score_set_events WHERE annotation = :a").bindparams(
            a=ANNOUNCEMENT
        )
    ).scalar_one()
    if has_policy and not already:
        events = sa.table(
            "score_set_events",
            sa.column("timestamp", sa.DateTime(timezone=True)),
            sa.column("actor", sa.String),
            sa.column("scope", sa.String),
            sa.column("added", sa.JSON),
            sa.column("removed", sa.JSON),
            sa.column("annotation", sa.String),
        )
        op.bulk_insert(
            events,
            [
                {
                    "timestamp": ANNOUNCED_AT,
                    "actor": ACTOR,
                    "scope": "install",
                    "added": [],
                    "removed": [],
                    "annotation": ANNOUNCEMENT,
                }
            ],
        )


def downgrade() -> None:
    op.execute(
        sa.text("DELETE FROM score_set_events WHERE actor = :actor AND annotation = :a").bindparams(
            actor=ACTOR, a=ANNOUNCEMENT
        )
    )
    with op.batch_alter_table("repos") as batch_op:
        batch_op.drop_column("applicability_overrides")
        batch_op.drop_column("traits")
