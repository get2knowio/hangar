"""Catalog v3's migration (``c6d2a8e4f1b7``): no schema change, and one score-history entry
announcing that ``secret_scanning`` and ``dep_review`` became public-only (and that
``private_vulnerability_reporting`` arrived in preview) on an install that has a policy. Upgrade,
idempotence, downgrade and the pre-Alembic mirror are covered here; the release fixtures are
upgraded in ``test_upgrade_from_release.py``, ``test_upgrade_from_v0_4_0.py`` and
``test_upgrade_from_v0_5_0.py``.
"""

from __future__ import annotations

import asyncio
import json

from alembic import command
from sqlalchemy import text

from hangar.persistence.db import (
    _PUBLIC_ONLY_ANNOUNCED_AT,
    _PUBLIC_ONLY_ANNOUNCEMENT,
    _alembic_config,
    apply_migrations,
    get_engine,
)

PARENT = "f3b8d2a6c4e1"
REVISION = "c6d2a8e4f1b7"
ACTOR = "hangar upgrade"


async def _rows(sql: str) -> list[tuple]:
    async with get_engine().connect() as conn:
        return [tuple(r) for r in (await conn.execute(text(sql))).all()]


async def _announcements() -> list[tuple]:
    return await _rows(
        "SELECT actor, scope, policy_id, connection_id, repo_id, added, removed, annotation "
        f"FROM score_set_events WHERE actor = '{ACTOR}' AND annotation LIKE 'Catalog v3:%'"
    )


async def _at_parent(*, with_policy: bool) -> None:
    await asyncio.to_thread(command.upgrade, _alembic_config(), PARENT)
    if with_policy:
        async with get_engine().begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO policy (id, name, entries, catalog_version) "
                    "VALUES ('default', 'Fleet baseline', '[]', 1)"
                )
            )


async def test_upgrade_on_an_install_with_a_policy_announces_the_rules_once() -> None:
    await _at_parent(with_policy=True)
    spec_018 = await _rows("SELECT annotation FROM score_set_events")

    await apply_migrations()  # managed → upgrade head

    (announced,) = await _announcements()
    actor, scope, policy_id, connection_id, repo_id, added, removed, annotation = announced
    assert (actor, scope, policy_id, connection_id, repo_id) == (ACTOR, "install", None, None, None)
    assert json.loads(added) == [] and json.loads(removed) == []
    for check_id in ("secret_scanning", "dep_review", "private_vulnerability_reporting"):
        assert check_id in annotation
    # Everything before it is untouched.
    assert (await _rows("SELECT annotation FROM score_set_events ORDER BY id"))[:-1] == spec_018


async def test_upgrade_without_a_policy_announces_nothing() -> None:
    await _at_parent(with_policy=False)
    await apply_migrations()
    assert await _announcements() == []


async def test_a_fresh_install_announces_nothing() -> None:
    await apply_migrations()  # fresh → create_all + stamp head
    assert await _announcements() == []


async def test_downgrade_removes_only_its_entry_and_reupgrade_announces_once() -> None:
    await _at_parent(with_policy=True)
    await apply_migrations()
    assert len(await _announcements()) == 1
    others = await _rows("SELECT id FROM score_set_events WHERE annotation NOT LIKE 'Catalog v3:%'")

    await asyncio.to_thread(command.downgrade, _alembic_config(), PARENT)
    assert await _announcements() == []
    assert (
        await _rows("SELECT id FROM score_set_events WHERE annotation NOT LIKE 'Catalog v3:%'")
        == others
    )

    await asyncio.to_thread(command.upgrade, _alembic_config(), REVISION)
    assert len(await _announcements()) == 1


def test_the_pre_alembic_mirror_writes_the_migrations_words() -> None:
    """The reconcile path's copy must be the migration's, word for word and date for date, so a
    legacy upgrade and an Alembic one leave the same history."""
    import importlib.util

    from hangar.persistence.db import _migrations_dir

    path = _migrations_dir() / "versions" / "c6d2a8e4f1b7_public_only_rules.py"
    spec = importlib.util.spec_from_file_location("public_only_rules", path)
    assert spec is not None and spec.loader is not None
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    assert _PUBLIC_ONLY_ANNOUNCEMENT == mig.ANNOUNCEMENT
    assert _PUBLIC_ONLY_ANNOUNCED_AT == mig.ANNOUNCED_AT
