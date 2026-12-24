"""The spec 018 migration (``f3b8d2a6c4e1``): two nullable columns, no backfill, and one
score-history entry announcing the applicability rules on an install that has a policy
(research R9). Upgrade on a populated database, idempotence and downgrade are covered here; the
release fixtures (v0.3.11, v0.4.0) are upgraded in ``test_upgrade_from_release.py`` and
``test_upgrade_from_v0_4_0.py``.
"""

from __future__ import annotations

import asyncio
import json

from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from hangar.persistence.db import _alembic_config, apply_migrations, get_engine

PARENT = "e7f1a3c5b9d2"
REVISION = "f3b8d2a6c4e1"
ACTOR = "hangar upgrade"


async def _columns(table: str) -> set[str]:
    def _read(sync_conn: Connection) -> set[str]:
        return {c["name"] for c in inspect(sync_conn).get_columns(table)}

    async with get_engine().connect() as conn:
        return await conn.run_sync(_read)


async def _rows(sql: str) -> list[tuple]:
    async with get_engine().connect() as conn:
        return [tuple(r) for r in (await conn.execute(text(sql))).all()]


def _insert(sync_conn: Connection, table: str, values: dict[str, object]) -> None:
    """Insert one row into ``table`` as the schema stands at this revision: the given values,
    plus a type-appropriate value for every other NOT NULL column."""
    row = dict(values)
    for c in inspect(sync_conn).get_columns(table):
        name = c["name"]
        if name in row or c.get("nullable", True) or c.get("primary_key"):
            continue
        type_ = str(c["type"]).upper()
        row[name] = 0 if "INT" in type_ or "BOOL" in type_ else "[]" if "JSON" in type_ else "x"
    cols = ", ".join(row)
    sync_conn.execute(
        text(f"INSERT INTO {table} ({cols}) VALUES ({', '.join(':' + k for k in row)})"), row
    )


async def _populate_at_parent(*, with_policy: bool) -> None:
    await asyncio.to_thread(command.upgrade, _alembic_config(), PARENT)
    async with get_engine().begin() as conn:
        if with_policy:
            await conn.execute(
                text(
                    "INSERT INTO policy (id, name, entries, catalog_version) "
                    "VALUES ('default', 'Fleet baseline', '[]', 1)"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO score_set_events (timestamp, actor, scope, policy_id, added, "
                    "removed, annotation) VALUES ('2026-01-01 00:00:00', 'ops', 'policy', "
                    "'default', '[]', '[\"conventional\"]', '-1 check (conventional)')"
                )
            )
        await conn.run_sync(_insert, "connections", {"id": "c1"})
        await conn.run_sync(
            _insert,
            "repos",
            {"id": "r1", "connection_id": "c1", "fails": '["license"]', "unknowns": "[]"},
        )


async def _announcements() -> list[tuple]:
    return await _rows(
        "SELECT actor, scope, policy_id, connection_id, repo_id, added, removed, annotation "
        f"FROM score_set_events WHERE actor = '{ACTOR}' "
        "AND annotation LIKE 'Applicability rules introduced%'"
    )


async def test_upgrade_on_a_populated_install_adds_columns_and_one_announcement() -> None:
    await _populate_at_parent(with_policy=True)

    await apply_migrations()  # managed → upgrade head

    assert {"traits", "applicability_overrides"} <= await _columns("repos")
    # No backfill: the existing snapshot has no facts (it reads awaiting_evaluation) and no
    # override; its findings are untouched.
    assert await _rows("SELECT traits, applicability_overrides, fails FROM repos") == [
        (None, None, '["license"]')
    ]
    (announced,) = await _announcements()
    actor, scope, policy_id, connection_id, repo_id, added, removed, annotation = announced
    assert (actor, scope, policy_id, connection_id, repo_id) == (
        ACTOR,
        "install",
        None,  # install-wide, and no policy was changed
        None,
        None,
    )
    assert json.loads(added) == [] and json.loads(removed) == []
    assert annotation.startswith("Applicability rules introduced: pinned_deps")
    for check_id in (
        "actions_pinned_sha",
        "dangerous_workflow",
        "release_health",
        "signed_releases",
        "lockfile",
        "two_fa",
    ):
        assert check_id in annotation
    # The operator's own history is kept, and the announcement comes after it (then catalog
    # v3's, from the next migration: test_public_only_migration.py).
    assert [r[0] for r in await _rows("SELECT actor FROM score_set_events ORDER BY id")] == [
        "ops",
        ACTOR,
        ACTOR,
    ]


async def test_upgrade_without_a_policy_announces_nothing() -> None:
    await _populate_at_parent(with_policy=False)
    await apply_migrations()
    assert await _announcements() == []


async def test_a_fresh_install_announces_nothing() -> None:
    await apply_migrations()  # fresh → create_all + stamp head
    assert await _announcements() == []
    assert {"traits", "applicability_overrides"} <= await _columns("repos")


async def test_downgrade_round_trips_and_reupgrade_announces_once() -> None:
    await _populate_at_parent(with_policy=True)
    await apply_migrations()
    assert len(await _announcements()) == 1

    await asyncio.to_thread(command.downgrade, _alembic_config(), PARENT)
    cols = await _columns("repos")
    assert "traits" not in cols and "applicability_overrides" not in cols
    assert await _announcements() == []
    assert [r[0] for r in await _rows("SELECT actor FROM score_set_events")] == ["ops"]
    assert await _rows("SELECT id, fails FROM repos") == [("r1", '["license"]')]

    await asyncio.to_thread(command.upgrade, _alembic_config(), REVISION)
    assert len(await _announcements()) == 1
