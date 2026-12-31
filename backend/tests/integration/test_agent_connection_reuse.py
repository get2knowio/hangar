"""A removed connection's id must never let an agent credential reach a NEW connection.

Connection ids are slugs of the label, so removing ``github-acme`` and adding another
connection labelled the same used to give the new one the very same id — and a service-token
scope or an issued token that listed the old id then silently reached the new connection, which
nobody granted (review of PR #321; spec 008 FR-004c; Constitution III). Two guards:

- removing a connection drops its id from the stored scope and from every unrevoked agent token,
  audited, in the same transaction as the removal;
- a new connection never gets an id that a stored scope or any agent token still lists.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AgentTokenRow, InstallSettingRow
from hangar.services import connections as conn_service
from hangar.services.service_token_scope import SETTING_KEY
from tests.integration.agent_support import agent_app, bearer, issue, run

SERVICE_TOKEN = "svc-Tk_" + "7f3Q9xLm2Ra8" * 3
ENV = {"HANGAR_AGENT_SERVICE_TOKEN": SERVICE_TOKEN}
SVC = bearer(SERVICE_TOKEN)
SCOPE = "/api/v1/access/agent-access/service-token"
SWITCH = "/api/v1/access/agent-access"
WHOAMI = "/api/v1/agent/whoami"
AUDIT = "/api/v1/providers/audit"


async def _add(label: str, owner: str) -> str:
    async with get_sessionmaker()() as s:
        c = await conn_service.add_connection(
            s, provider_type="github", label=label, scope="org", credential="ghp_dummy", owner=owner
        )
        await s.commit()
        return c.id


def _seen(c: Any, headers: dict[str, str]) -> list[str]:
    return [x["connection_id"] for x in c.get(WHOAMI, headers=headers).json()["connections"]]


async def _token(token_id: str) -> AgentTokenRow:
    async with get_sessionmaker()() as s:
        row = await s.get(AgentTokenRow, token_id)
        assert row is not None
        return row


def _labels(c: Any) -> list[str]:
    return [
        e["check_label"] for e in c.get(AUDIT).json() if e["connection_label"] == "Agent access"
    ]


def test_a_scoped_service_token_never_reaches_a_re_added_connection(monkeypatch) -> None:
    with agent_app(monkeypatch, **ENV) as c:
        cid = run(_add("github:acme", "acme"))
        r = c.put(SCOPE, json={"all_connections": False, "connection_ids": [cid], "verify": False})
        assert r.status_code == 200, r.text
        assert _seen(c, SVC) == [cid]
        assert c.delete(f"/api/v1/providers/{cid}").status_code == 200
        # Dropped from the stored scope, audited.
        scope = c.get(SWITCH).json()["service_token_scope"]
        assert (scope["source"], scope["all_connections"], scope["connection_ids"]) == (
            "hangar",
            False,
            [],
        )
        assert "Service token scope changed" in _labels(c)
        # A different org with a label that slugs the same way: never reached.
        cid2 = run(_add("github:acme", "totally-different-org"))
        assert _seen(c, SVC) == []
        assert cid2 not in c.get(SWITCH).json()["service_token_scope"]["connection_ids"]


def test_an_issued_token_never_reaches_a_re_added_connection(monkeypatch) -> None:
    with agent_app(monkeypatch, **ENV) as c:
        cid = run(_add("github:acme", "acme"))
        token, info = issue(c, [cid, "gh-main"])
        assert sorted(_seen(c, bearer(token))) == sorted([cid, "gh-main"])
        assert c.delete(f"/api/v1/providers/{cid}").status_code == 200
        assert run(_token(info["id"])).connection_ids == ["gh-main"]
        assert "Agent token connection dropped" in _labels(c)
        run(_add("github:acme", "totally-different-org"))
        assert _seen(c, bearer(token)) == ["gh-main"]


def test_an_issued_token_naming_repos_keeps_none_of_the_removed_connection(monkeypatch) -> None:
    with agent_app(monkeypatch, **ENV) as c:
        token, info = issue(c, ["gitea"], repos=[{"connection_id": "gitea", "repo_id": "lan-dns"}])
        assert c.delete("/api/v1/providers/gitea").status_code == 200
        row = run(_token(info["id"]))
        # Fail closed: an empty list, never None (which would mean "every repository").
        assert row.connection_ids == [] and row.repos == []
        assert _seen(c, bearer(token)) == []


def test_ids_still_listed_by_a_credential_are_never_handed_out(monkeypatch) -> None:
    """Belt and braces: even if a credential still lists an id (say, a revoked token, which
    removal leaves untouched), a new connection never gets it."""
    with agent_app(monkeypatch, **ENV) as c:

        async def store() -> None:
            async with get_sessionmaker()() as s:
                s.add(
                    InstallSettingRow(
                        key=SETTING_KEY,
                        value={"connection_ids": ["github-acme"], "verify": False},
                        updated_at=datetime.now(UTC),
                        updated_by="earlier",
                    )
                )
                await s.commit()

        run(store())
        assert run(_add("github:acme", "acme")) == "github-acme-2"
        assert _seen(c, SVC) == []
        token, info = issue(c, ["github-acme-2"])
        c.delete(f"/api/v1/access/agent-tokens/{info['id']}")
        assert c.delete("/api/v1/providers/github-acme-2").status_code == 200
        # The revoked token still lists it, so it is not reused either.
        assert run(_add("github:acme", "other")) == "github-acme-3"
        assert c.get(WHOAMI, headers=bearer(token)).status_code == 401
