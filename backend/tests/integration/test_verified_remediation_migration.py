"""Spec 009 migration c9f0d2e4a6b8: a live ``fixed`` row loses its pass, keeps its evidence.

Before spec 009, "Mark merged" and a settings write stored ``fixed``, which counted as a pass.
Neither came from a provider read, so on a LIVE connection the migration converts the row to
its evidence state (``merged`` for a PR, ``applied`` for a settings write) — reconcilable, and
never a pass. Demo rows stay ``fixed`` and are labelled simulated. Both the Alembic path and
the pre-Alembic reconcile path apply the same rule.
"""

from __future__ import annotations

import asyncio

from alembic import command
from sqlalchemy import text

from hangar.persistence.db import (
    _alembic_config,
    _convert_legacy_fixed,
    apply_migrations,
    create_all,
    get_engine,
)

PARENT = "a1d5e7c3f9b2"

_CONNECTIONS = (
    "INSERT INTO connections (id, label, provider_type, scope, auth_mode, base_url, is_demo, "
    "granted_capabilities) VALUES "
    "('live', 'gh:acme', 'github', 'org', 'pat', 'https://github.com', 0, '[]'), "
    "('demo', 'gh:demo', 'github', 'org', 'demo', 'https://github.com', 1, '[]')"
)
_REMEDIATIONS = (
    "INSERT INTO remediations (connection_id, repo_id, check_id, kind, state, pr_number) VALUES "
    "('live', 'api', 'license', 'config_pr', 'fixed', 7), "
    "('live', 'api', 'dependabot_alerts', 'settings_patch', 'fixed', NULL), "
    "('live', 'api', 'readme', 'config_pr', 'pr_open', 8), "
    "('demo', 'api', 'license', 'config_pr', 'fixed', 9)"
)


async def _rows() -> dict[tuple[str, str], tuple[str, object]]:
    async with get_engine().connect() as conn:
        result = await conn.execute(
            text("SELECT connection_id, check_id, state, simulated FROM remediations")
        )
        return {(r[0], r[1]): (r[2], r[3]) for r in result}


def _assert_converted(rows: dict[tuple[str, str], tuple[str, object]]) -> None:
    assert rows[("live", "license")][0] == "merged"
    assert rows[("live", "dependabot_alerts")][0] == "applied"
    assert rows[("live", "readme")][0] == "pr_open"  # in-flight rows are untouched
    assert rows[("demo", "license")] == ("fixed", 1)
    assert not rows[("live", "license")][1]


async def test_alembic_upgrade_converts_live_fixed_rows() -> None:
    await asyncio.to_thread(command.upgrade, _alembic_config(), PARENT)
    async with get_engine().begin() as conn:
        await conn.execute(text(_CONNECTIONS))
        await conn.execute(text(_REMEDIATIONS))

    await apply_migrations()  # managed -> upgrade head

    _assert_converted(await _rows())


async def test_pre_alembic_reconcile_path_applies_the_same_rule() -> None:
    await create_all()
    async with get_engine().begin() as conn:
        await conn.execute(text(_CONNECTIONS))
        await conn.execute(text(_REMEDIATIONS))
        await conn.run_sync(_convert_legacy_fixed)

    _assert_converted(await _rows())


async def test_a_converted_row_is_reconcilable_and_never_a_pass() -> None:
    """The converted states are ones "Check with provider" accepts (a PR number, or a
    settings write verified by a fresh read)."""
    from hangar.services.remediation_reconcile import _RECONCILABLE

    assert {"merged", "applied"} <= _RECONCILABLE
