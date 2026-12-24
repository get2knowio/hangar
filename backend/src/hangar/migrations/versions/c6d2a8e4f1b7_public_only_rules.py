"""public-only rules for paid features, private vulnerability reporting (catalog v3)

Catalog version 3 adds the repository fact ``public`` (read off the repository body the sync
already fetches, stored in ``repos.traits`` — no schema change) and uses it in three
applicability rules: ``secret_scanning`` and ``dep_review`` now count only on public
repositories, because their feature is a paid add-on on private ones, and the new
``private_vulnerability_reporting`` check exists only on public repositories (it arrives in
preview, as every check after the baseline does).

The two rules on existing checks take effect on upgrade, as spec 018's did: a private
repository's figure changes. So that the change reads as a rule change rather than
repositories getting better or worse, an install that already holds a policy gets ONE
install-scope ``score_set_events`` entry naming it. A fresh install's chain runs before its
policy is seeded, so it gets none. The entry is dated when the rules entered the catalog (a
constant), so upgrading the same database twice gives identical results.

A snapshot stored before this revision has no ``public`` fact, so those checks read
``unknown`` (``applicability_undetermined``) on it until its next sync — never a figure
computed on a guess (Constitution VIII).

The pre-Alembic reconcile path mirrors the announcement (``persistence/db.py``).

Revision ID: c6d2a8e4f1b7
Revises: f3b8d2a6c4e1
Create Date: 2026-12-24 06:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c6d2a8e4f1b7"
down_revision: str | None = "f3b8d2a6c4e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ANNOUNCEMENT = (
    "Catalog v3: secret_scanning and dep_review now count only on public repositories "
    "(paid add-ons on private ones); private_vulnerability_reporting added in preview"
)
ANNOUNCED_AT = datetime(2026, 12, 24, tzinfo=UTC)
ACTOR = "hangar upgrade"


def upgrade() -> None:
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
