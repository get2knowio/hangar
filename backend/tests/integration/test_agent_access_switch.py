"""Switching the agent channel (MCP) on and off from inside Hangar.

``HANGAR_AGENT_ACCESS`` used to be the only control, so an operator whose installer fixed it at
install time could never open (or close) the channel. Now an admitted operator switches it on the
Providers screen; the stored choice wins over the variable, unless the host operator locked it
with ``HANGAR_AGENT_ACCESS_LOCKED``.

Constitution III (non-negotiable): the switch is resolved on EVERY agent request — turning it off
refuses existing tokens on the very next call, with no restart — and it is reachable only past the
normal access boundary, never with an agent token. Constitution II/VIII: every real change is
audited, and a no-op writes nothing.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from hangar.config import Settings, set_settings
from hangar.persistence.db import _alembic_config, apply_migrations, get_engine, get_sessionmaker
from hangar.persistence.models import AgentTokenRow, InstallSettingRow
from hangar.services.agent_access import SETTING_KEY
from tests.integration.agent_support import agent_app, bearer, issue, run
from tests.integration.test_mcp_http import ALL_TOOLS, rpc, tools_list

SWITCH = "/api/v1/access/agent-access"
TOKENS = "/api/v1/access/agent-tokens"
WHOAMI = "/api/v1/agent/whoami"
AUDIT = "/api/v1/providers/audit"
PARENT = "c6d2a8e4f1b7"
REVISION = "a7d3e9b1c5f2"


def _app(monkeypatch: Any, **env: str) -> TestClient:
    monkeypatch.delenv("HANGAR_AGENT_ACCESS", raising=False)
    monkeypatch.delenv("HANGAR_AGENT_ACCESS_LOCKED", raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    set_settings(Settings())
    from hangar.main import create_app

    return TestClient(create_app())


def _switch(c: TestClient, enabled: bool, **kw: Any) -> Any:
    return c.put(SWITCH, json={"enabled": enabled}, **kw)


def _agent_audit(c: TestClient) -> list[dict]:
    return [e for e in c.get(AUDIT).json() if e["connection_label"] == "Agent access"]


async def _stored() -> InstallSettingRow | None:
    async with get_sessionmaker()() as s:
        return await s.get(InstallSettingRow, SETTING_KEY)


async def _token_row(token_id: str) -> AgentTokenRow | None:
    async with get_sessionmaker()() as s:
        return await s.get(AgentTokenRow, token_id)


async def _store(value: Any) -> None:
    async with get_sessionmaker()() as s:
        s.add(
            InstallSettingRow(
                key=SETTING_KEY, value=value, updated_at=datetime.now(UTC), updated_by="earlier"
            )
        )
        await s.commit()


# ------------------------------------------------------------ environment default
def test_with_nothing_switched_the_environment_variable_decides(monkeypatch) -> None:
    with _app(monkeypatch) as c:
        s = c.get(SWITCH).json()
        assert s == {
            "enabled": False,
            "source": "environment",
            "environment_default": False,
            "locked": False,
            "updated_at": None,
            "updated_by": None,
            "mcp_path": "/mcp",
        }
        assert c.get(TOKENS).json()["agent_access_enabled"] is False
        assert run(_stored()) is None
    with _app(monkeypatch, HANGAR_AGENT_ACCESS="true") as c:
        s = c.get(SWITCH).json()
        assert (s["enabled"], s["source"], s["environment_default"]) == (True, "environment", True)
        token, _ = issue(c, ["gh-main"])
        assert c.get(WHOAMI, headers=bearer(token)).status_code == 200
        assert run(_stored()) is None  # reading never stores a choice


# --------------------------------------------------------------------- switch on
def test_switching_on_in_hangar_opens_mcp_without_a_restart(monkeypatch) -> None:
    with _app(monkeypatch) as c:  # HANGAR_AGENT_ACCESS unset → off
        r = rpc(c, "tools/list", token="hgr_at_000000000000_" + "a" * 43)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "agent_access_disabled"
        assert c.post(TOKENS, json={"name": "x", "connection_ids": ["gh-main"]}).status_code == 409

        r = _switch(c, True)
        assert r.status_code == 200, r.text
        s = r.json()
        assert (s["enabled"], s["source"], s["environment_default"]) == (True, "hangar", False)
        assert s["updated_by"] == "local-operator" and s["updated_at"] is not None
        assert c.get(SWITCH).json() == s

        token, info = issue(c, ["gh-main"])
        assert info["active"] is True and info["suspended"] is False
        assert tools_list(c, token) == ALL_TOOLS[:3]
        assert c.get(WHOAMI, headers=bearer(token)).status_code == 200


def test_a_stored_choice_survives_a_restart_and_wins_over_the_variable(monkeypatch) -> None:
    with _app(monkeypatch, HANGAR_AGENT_ACCESS="true") as c:
        token, _ = issue(c, ["gh-main"])
        assert _switch(c, False).json()["enabled"] is False
    with _app(monkeypatch, HANGAR_AGENT_ACCESS="true") as c:  # restart, variable still true
        s = c.get(SWITCH).json()
        assert (s["enabled"], s["source"], s["environment_default"]) == (False, "hangar", True)
        r = c.get(WHOAMI, headers=bearer(token))
        assert r.status_code == 403 and r.json()["detail"]["code"] == "agent_access_disabled"


# -------------------------------------------------------------------- switch off
def test_switching_off_refuses_existing_tokens_at_once_and_suspends_them(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        token, info = issue(c, ["gh-main"])
        assert tools_list(c, token) == ALL_TOOLS[:3]

        r = _switch(c, False)
        assert r.status_code == 200 and r.json()["enabled"] is False

        # The very next request, same process, no restart: refused on both agent paths.
        r = rpc(c, "tools/list", token=token)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "agent_access_disabled"
        assert "Providers → Agent access" in r.json()["detail"]["action"]
        r = c.get(WHOAMI, headers=bearer(token))
        assert r.status_code == 403 and r.json()["detail"]["code"] == "agent_access_disabled"
        r = rpc(c, "initialize", {}, token=token)
        assert r.status_code == 403

        # Not deleted, not revoked: listed as suspended, and no new token can be issued.
        row = run(_token_row(info["id"]))
        assert row is not None and row.revoked_at is None
        listing = c.get(TOKENS).json()
        assert listing["agent_access_enabled"] is False
        (t,) = listing["tokens"]
        assert (t["active"], t["suspended"]) == (False, True)
        r = c.post(TOKENS, json={"name": "x", "connection_ids": ["gh-main"]})
        assert r.status_code == 409 and "Turn agent access on" in r.json()["detail"]
        # Switched back on: the suspended token is honoured again, as it was.
        assert _switch(c, True).json()["enabled"] is True
        assert tools_list(c, token) == ALL_TOOLS[:3]  # the suspended token works again


def test_a_revoked_or_expired_token_is_not_reported_as_suspended(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        _, info = issue(c, ["gh-main"])
        _switch(c, False)
        r = c.delete(f"{TOKENS}/{info['id']}")
        assert r.status_code == 200
        assert (r.json()["info"]["active"], r.json()["info"]["suspended"]) == (False, False)


# --------------------------------------------------------------------- lock
def test_the_host_lock_makes_the_variable_final_and_refuses_the_switch(monkeypatch) -> None:
    with _app(monkeypatch, HANGAR_AGENT_ACCESS_LOCKED="true") as c:
        s = c.get(SWITCH).json()
        assert (s["enabled"], s["source"], s["locked"]) == (False, "environment", True)
        r = _switch(c, True)
        assert r.status_code == 409 and "HANGAR_AGENT_ACCESS_LOCKED" in r.json()["detail"]
        assert run(_stored()) is None
        assert _agent_audit(c) == []
        # A choice stored before the lock (or written by hand) is ignored while locked.
        run(_store(True))
        assert c.get(SWITCH).json()["enabled"] is False
        r = c.get(WHOAMI, headers=bearer("hgr_at_000000000000_" + "a" * 43))
        assert r.status_code == 403
        assert "HANGAR_AGENT_ACCESS_LOCKED" in r.json()["detail"]["action"]
        r = c.post(TOKENS, json={"name": "x", "connection_ids": ["gh-main"]})
        assert r.status_code == 409 and "locked" in r.json()["detail"]


def test_a_lock_with_access_on_keeps_it_on_and_refuses_switching_off(monkeypatch) -> None:
    with _app(monkeypatch, HANGAR_AGENT_ACCESS="true", HANGAR_AGENT_ACCESS_LOCKED="true") as c:
        assert _switch(c, False).status_code == 409
        token, _ = issue(c, ["gh-main"])
        assert c.get(WHOAMI, headers=bearer(token)).status_code == 200


def test_a_stored_value_that_is_not_a_boolean_is_not_a_choice(monkeypatch) -> None:
    with _app(monkeypatch) as c:
        run(_store("true"))
        s = c.get(SWITCH).json()
        assert (s["enabled"], s["source"]) == (False, "environment")


# --------------------------------------------------------------------- audit
def test_each_real_change_is_audited_and_a_no_op_writes_nothing(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        issue(c, ["gh-main"])
        assert _switch(c, True).json()["source"] == "environment"  # already on: no-op
        assert _agent_audit(c) == [] and run(_stored()) is None

        _switch(c, False)
        _switch(c, False)  # no-op
        _switch(c, True)
        entries = _agent_audit(c)  # newest first
        assert [e["check_label"] for e in entries] == [
            "Agent access turned on",
            "Agent access turned off",
        ]
        assert {e["actor"] for e in entries} == {"local-operator"}
        assert {e["repo_id"] for e in entries} == {"-"}
        assert "1 unrevoked, unexpired token(s) suspended, not deleted" in entries[1]["result"]


def test_the_switch_needs_the_operator_and_never_an_agent_token(monkeypatch) -> None:
    proxy = {"X-Hangar-Proxy-Secret": "p" * 40}
    env = {
        "HANGAR_ACCESS_MODE": "forward-auth",
        "HANGAR_FORWARD_AUTH_ALLOWED_USER": "paul",
        "HANGAR_TRUSTED_PROXY_SECRET": "p" * 40,
    }
    with agent_app(monkeypatch, **env) as c:
        token, _ = issue(c, ["gh-main"], headers={**proxy, "Remote-User": "paul"})
        # No identity (an agent token is not honoured off the agent paths): refused.
        assert _switch(c, False, headers={**bearer(token), **proxy}).status_code == 401
        assert _switch(c, False, headers=bearer(token)).status_code == 403
        assert c.get(SWITCH, headers={**proxy, "Remote-User": "mallory"}).status_code == 403
        # The operator through the proxy: switched, and recorded as them.
        r = _switch(c, False, headers={**proxy, "Remote-User": "paul"})
        assert r.status_code == 200 and r.json()["updated_by"] == "paul"
        audit = c.get(AUDIT, headers={**proxy, "Remote-User": "paul"}).json()
        assert audit[0]["check_label"] == "Agent access turned off"
        assert audit[0]["actor"] == "paul"
        r = c.get(WHOAMI, headers={**bearer(token), **proxy})
        assert r.status_code == 403 and r.json()["detail"]["code"] == "agent_access_disabled"


# --------------------------------------------------------------------- posture
def test_the_posture_follows_the_effective_state(monkeypatch) -> None:
    def codes(c: TestClient) -> dict[str, str]:
        return {w["code"]: w["message"] for w in c.get("/api/v1/access").json()["warnings"]}

    with _app(monkeypatch) as c:
        assert "agent-access" not in codes(c)
        _switch(c, True)
        warning = codes(c)["agent-access"]
        assert "turned on in Hangar by local-operator" in warning
        _switch(c, False)
        assert "agent-access" not in codes(c)
    with _app(monkeypatch, HANGAR_AGENT_ACCESS="true") as c:
        # The choice stored above still wins over the variable after a restart.
        assert "agent-access" not in codes(c)


def test_the_posture_names_the_variable_when_it_decides(monkeypatch) -> None:
    with _app(monkeypatch, HANGAR_AGENT_ACCESS="true") as c:
        warnings = {w["code"]: w["message"] for w in c.get("/api/v1/access").json()["warnings"]}
        assert warnings["agent-access"].startswith("HANGAR_AGENT_ACCESS=true")
        assert "turn it off on the Providers screen" in warnings["agent-access"]


# --------------------------------------------------------------------- migration
async def _tables() -> set[str]:
    async with get_engine().connect() as conn:
        return set(await conn.run_sync(lambda sc: inspect(sc).get_table_names()))


async def test_migration_adds_an_empty_table_and_downgrade_removes_it() -> None:
    await asyncio.to_thread(command.upgrade, _alembic_config(), PARENT)
    assert "install_settings" not in await _tables()

    await apply_migrations()  # managed → upgrade head
    assert "install_settings" in await _tables()
    async with get_engine().connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM install_settings"))).scalar() == 0
        head = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
    assert head == REVISION

    await asyncio.to_thread(command.downgrade, _alembic_config(), PARENT)
    assert "install_settings" not in await _tables()
    await asyncio.to_thread(command.upgrade, _alembic_config(), REVISION)
    assert "install_settings" in await _tables()


def test_an_upgraded_v0_5_0_install_keeps_following_the_variable(tmp_path, monkeypatch) -> None:
    """A real v0.5.0 database: the upgrade adds the empty table, stores no choice, and agent
    access keeps doing whatever HANGAR_AGENT_ACCESS says until someone switches it."""
    import sqlite3

    from hangar.persistence.db import _script_directory
    from tests.recovery_helpers import FIXTURE_V0_5_0, load_fixture, revision, use_database

    db = load_fixture(tmp_path / "data" / "hangar.db", FIXTURE_V0_5_0)
    monkeypatch.delenv("HANGAR_AGENT_ACCESS_LOCKED", raising=False)
    use_database(monkeypatch, db, HANGAR_AGENT_ACCESS="true")
    from hangar.main import create_app

    with TestClient(create_app()) as c:
        assert revision(db) == _script_directory().get_current_head() == REVISION
        with sqlite3.connect(db) as conn:
            assert conn.execute("SELECT count(*) FROM install_settings").fetchone() == (0,)
        s = c.get(SWITCH).json()
        assert (s["enabled"], s["source"]) == (True, "environment")
        assert _switch(c, False).json()["source"] == "hangar"
        with sqlite3.connect(db) as conn:
            assert conn.execute("SELECT key, value FROM install_settings").fetchall() == [
                (SETTING_KEY, "false")
            ]
