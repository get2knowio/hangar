"""Scoping the service token from Hangar (connections, and whether it may verify).

The service token (``HANGAR_AGENT_SERVICE_TOKEN``) reaches every connection unless an operator
narrows it. Constitution III (non-negotiable): the narrowing is enforced on EVERY agent request
through the principal's connection list — the same path that scopes an issued token — so no agent
route or MCP tool sees past it; ``HANGAR_AGENT_SERVICE_TOKEN_VERIFY`` is only the default until a
scope is stored; an unreadable stored scope reaches nothing (fail closed); never ``fix:pr``.
Constitution II/VIII: each real change is audited and a no-op writes nothing.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select

from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import InstallSettingRow, RepoRow
from hangar.services.service_token_scope import SETTING_KEY
from tests.integration.agent_support import agent_app, bearer, run
from tests.integration.test_agent_findings import _add_connection, _repo
from tests.integration.test_mcp_http import _FA, _PROXY, ALL_TOOLS, call, err, ok, tools_list

SERVICE_TOKEN = "svc-Tk_" + "7f3Q9xLm2Ra8" * 3
ENV = {"HANGAR_AGENT_SERVICE_TOKEN": SERVICE_TOKEN}
SVC = bearer(SERVICE_TOKEN)
SCOPE = "/api/v1/access/agent-access/service-token"
SWITCH = "/api/v1/access/agent-access"
WHOAMI = "/api/v1/agent/whoami"
AUDIT = "/api/v1/providers/audit"
READ_TOOLS = ALL_TOOLS[:3]


@pytest.fixture
def app(monkeypatch):
    with agent_app(monkeypatch, **ENV) as c:
        # Two demo connections whose repos resolve by remote, so resolve is covered too.
        run(_add_connection("acme", "acme", [_repo("api")]))
        run(_add_connection("beta", "beta", [_repo("web")]))
        yield c


def _put(c: Any, *, all_connections: bool, ids: list[str] | None = None, verify: bool) -> Any:
    return c.put(
        SCOPE,
        json={"all_connections": all_connections, "connection_ids": ids or [], "verify": verify},
    )


def _whoami_connections(c: Any) -> list[str]:
    return [x["connection_id"] for x in c.get(WHOAMI, headers=SVC).json()["connections"]]


async def _all_connections() -> list[str]:
    async with get_sessionmaker()() as s:
        rows = (await s.execute(select(RepoRow.connection_id).distinct())).scalars()
        return sorted(set(rows))


async def _store_raw(value: Any) -> None:
    async with get_sessionmaker()() as s:
        s.add(
            InstallSettingRow(
                key=SETTING_KEY, value=value, updated_at=datetime.now(UTC), updated_by="earlier"
            )
        )
        await s.commit()


def _scope_audit(c: Any) -> list[dict]:
    return [e for e in c.get(AUDIT).json() if e["check_label"] == "Service token scope changed"]


# ------------------------------------------------------------------- defaults
def test_with_nothing_stored_it_reads_every_connection_and_follows_the_variable(app) -> None:
    s = app.get(SWITCH).json()["service_token_scope"]
    assert s == {
        "source": "environment",
        "all_connections": True,
        "connection_ids": [],
        "verify": False,
        "environment_verify": False,
        "verify_locked": False,
        "updated_at": None,
        "updated_by": None,
    }
    assert {"acme", "beta", "gh-main"} <= set(_whoami_connections(app))
    assert tools_list(app, SERVICE_TOKEN) == READ_TOOLS


def test_the_verify_variable_is_the_default_until_a_scope_is_stored(monkeypatch) -> None:
    with agent_app(monkeypatch, HANGAR_AGENT_SERVICE_TOKEN_VERIFY="true", **ENV) as c:
        assert c.get(SWITCH).json()["service_token_verify"] is True
        assert tools_list(c, SERVICE_TOKEN) == ALL_TOOLS[:4]
        # A stored choice wins over the variable…
        assert _put(c, all_connections=True, verify=False).status_code == 200
        s = c.get(SWITCH).json()
        assert s["service_token_verify"] is False
        assert s["service_token_scope"]["environment_verify"] is True
        assert s["service_token_scope"]["source"] == "hangar"
        assert tools_list(c, SERVICE_TOKEN) == READ_TOOLS
        r = c.post(
            "/api/v1/agent/repos/gh-main/get2know-web/verifications",
            json={"check_ids": ["security_md"]},
            headers=SVC,
        )
        assert r.status_code == 403 and r.json()["detail"]["code"] == "missing_scope"


def test_a_stored_verify_opens_verify_without_the_variable(app) -> None:
    assert _put(app, all_connections=True, verify=True).status_code == 200
    assert app.get(WHOAMI, headers=SVC).json()["scopes"] == ["findings:read", "verify"]
    assert tools_list(app, SERVICE_TOKEN) == ALL_TOOLS[:4]
    r = app.post(
        "/api/v1/agent/repos/gh-main/get2know-web/verifications",
        json={"check_ids": ["security_md"]},
        headers=SVC,
    )
    assert r.status_code == 202, r.text
    text = next(
        w["message"]
        for w in app.get("/api/v1/access").json()["warnings"]
        if w["code"] == "agent-service-token"
    )
    assert "may also request verifications" in text


def test_it_can_never_be_given_fix_pr(monkeypatch) -> None:
    with agent_app(monkeypatch, HANGAR_AGENT_FIX_PR="true", **ENV) as c:
        r = c.put(
            SCOPE,
            json={"all_connections": True, "connection_ids": [], "verify": True, "fix_pr": True},
        )
        assert r.status_code == 200  # an unknown key changes nothing
        assert "fix:pr" not in c.get(WHOAMI, headers=SVC).json()["scopes"]
        assert "hangar_open_fix_pr" not in tools_list(c, SERVICE_TOKEN)


# ----------------------------------------- connection narrowing on every route and tool
def test_narrowing_applies_to_every_agent_route_and_mcp_tool(app) -> None:
    # A verification made while it could still see beta: afterwards it must be out of reach.
    assert _put(app, all_connections=True, verify=True).status_code == 200
    r = app.post(
        "/api/v1/agent/repos/beta/web/verifications",
        json={"check_ids": ["security_md"]},
        headers=SVC,
    )
    assert r.status_code == 202, r.text
    beta_verification = r.json()["verification_id"]

    assert _put(app, all_connections=False, ids=["acme"], verify=True).status_code == 200
    assert _whoami_connections(app) == ["acme"]

    # In scope: answered.
    r = app.post(
        "/api/v1/agent/resolve", json={"remote_url": "git@github.com:acme/api.git"}, headers=SVC
    )
    assert r.status_code == 200 and r.json()["connection_id"] == "acme"
    r = app.get("/api/v1/agent/repos/acme/api/findings", headers=SVC)
    assert r.status_code == 200, r.text
    evaluation = r.json()["evaluation_id"]
    r = app.get(
        "/api/v1/agent/repos/acme/api/checks/security_md/plan",
        params={"evaluation_id": evaluation},
        headers=SVC,
    )
    assert r.status_code == 200, r.text

    # Out of scope: the same answer as a repository that does not exist.
    r = app.post(
        "/api/v1/agent/resolve", json={"remote_url": "git@github.com:beta/web.git"}, headers=SVC
    )
    assert r.status_code == 404 and r.json()["detail"]["code"] == "repo_not_found"
    for path in (
        "/api/v1/agent/repos/beta/web/findings",
        "/api/v1/agent/repos/gh-main/get2know-web/findings",
    ):
        r = app.get(path, headers=SVC)
        assert r.status_code == 404 and r.json()["detail"]["code"] == "repo_not_found", path
    r = app.get(
        "/api/v1/agent/repos/beta/web/checks/security_md/plan",
        params={"evaluation_id": evaluation},
        headers=SVC,
    )
    assert r.status_code == 404 and r.json()["detail"]["code"] == "repo_not_found"
    r = app.post(
        "/api/v1/agent/repos/beta/web/verifications",
        json={"check_ids": ["security_md"]},
        headers=SVC,
    )
    assert r.status_code == 404 and r.json()["detail"]["code"] == "repo_not_found"
    r = app.get(f"/api/v1/agent/verifications/{beta_verification}", headers=SVC)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "verification_not_found"
    r = app.post(
        "/api/v1/agent/repos/acme/api/checks/security_md/fix-pr",
        json={"plan_id": "x" * 40},
        headers=SVC,
    )
    assert r.status_code == 403 and r.json()["detail"]["code"] == "missing_scope"

    # The MCP tools answer exactly as the REST routes.
    args = {"connection_id": "beta", "repo_id": "web"}
    assert err(call(app, SERVICE_TOKEN, "hangar_list_findings", args))["code"] == "repo_not_found"
    e = err(
        call(
            app, SERVICE_TOKEN, "hangar_resolve_repo", {"remote_url": "git@github.com:beta/web.git"}
        )
    )
    assert e["code"] == "repo_not_found"
    e = err(
        call(
            app,
            SERVICE_TOKEN,
            "hangar_get_fix_plan",
            {**args, "check_id": "security_md", "evaluation_id": evaluation},
        )
    )
    assert e["code"] == "repo_not_found"
    e = err(call(app, SERVICE_TOKEN, "hangar_verify_fix", {**args, "check_ids": ["security_md"]}))
    assert e["code"] == "repo_not_found"
    page = ok(
        call(
            app, SERVICE_TOKEN, "hangar_list_findings", {"connection_id": "acme", "repo_id": "api"}
        )
    )
    assert page["evaluation_id"] == evaluation

    # Back to all connections: in view again on the next call.
    assert _put(app, all_connections=True, verify=False).status_code == 200
    assert app.get("/api/v1/agent/repos/beta/web/findings", headers=SVC).status_code == 200


def test_an_empty_choice_reaches_no_connection(app) -> None:
    assert _put(app, all_connections=False, ids=[], verify=False).status_code == 200
    assert _whoami_connections(app) == []
    r = app.get("/api/v1/agent/repos/acme/api/findings", headers=SVC)
    assert r.status_code == 404


def test_a_removed_connection_simply_matches_nothing(app) -> None:
    run(_store_raw({"connection_ids": ["gone", "acme"], "verify": False}))
    assert _whoami_connections(app) == ["acme"]
    s = app.get(SWITCH).json()["service_token_scope"]
    assert (s["source"], s["connection_ids"]) == ("hangar", ["gone", "acme"])


def test_a_connection_added_later_is_not_in_a_chosen_list(app) -> None:
    assert _put(app, all_connections=False, ids=["acme"], verify=False).status_code == 200
    run(_add_connection("gamma", "gamma", [_repo("x")]))
    assert _whoami_connections(app) == ["acme"]
    assert _put(app, all_connections=True, verify=False).status_code == 200
    assert "gamma" in _whoami_connections(app)


# ---------------------------------------------------------------- fail closed
@pytest.mark.parametrize(
    "value",
    [
        True,
        "all",
        [],
        {"connection_ids": None},
        {"connection_ids": None, "verify": "yes"},
        {"connection_ids": "acme", "verify": False},
        {"connection_ids": [1], "verify": False},
        {"connection_ids": [""], "verify": False},
        {"connection_ids": None, "verify": True, "extra": 1},
    ],
    ids=[
        "bool",
        "str",
        "list",
        "no-verify",
        "verify-str",
        "ids-str",
        "ids-int",
        "ids-empty",
        "extra",
    ],
)
def test_an_unreadable_stored_scope_reaches_nothing(monkeypatch, value: Any) -> None:
    with agent_app(monkeypatch, HANGAR_AGENT_SERVICE_TOKEN_VERIFY="true", **ENV) as c:
        run(_store_raw(value))
        s = c.get(SWITCH).json()
        assert s["service_token_scope"]["source"] == "invalid"
        assert s["service_token_verify"] is False
        me = c.get(WHOAMI, headers=SVC).json()
        assert me["connections"] == [] and me["scopes"] == ["findings:read"]
        assert tools_list(c, SERVICE_TOKEN) == READ_TOOLS
        r = c.get("/api/v1/agent/repos/gh-main/get2know-web/findings", headers=SVC)
        assert r.status_code == 404
        # Storing a scope again repairs it, and the audit says what it was.
        assert _put(c, all_connections=True, verify=False).status_code == 200
        assert c.get(SWITCH).json()["service_token_scope"]["source"] == "hangar"
        (entry,) = _scope_audit(c)
        assert "unreadable" in entry["result"]


# ------------------------------------------------------------- API rules + audit
def test_each_real_change_is_audited_and_a_no_op_writes_nothing(app) -> None:
    assert (
        _put(app, all_connections=False, ids=["beta", "acme", "acme"], verify=False).status_code
        == 200
    )
    s = app.get(SWITCH).json()["service_token_scope"]
    assert s["connection_ids"] == ["acme", "beta"] and s["updated_by"]
    assert _put(app, all_connections=False, ids=["acme", "beta"], verify=False).status_code == 200
    assert len(_scope_audit(app)) == 1
    assert _put(app, all_connections=False, ids=["acme", "beta"], verify=True).status_code == 200
    entries = _scope_audit(app)
    assert len(entries) == 2
    assert "acme, beta; may verify" in entries[0]["result"]
    assert "never fix:pr" in entries[0]["result"]


def test_unknown_connections_and_contradictions_are_refused(app) -> None:
    r = _put(app, all_connections=False, ids=["acme", "nope"], verify=False)
    assert r.status_code == 422 and "nope" in r.json()["detail"]
    r = _put(app, all_connections=True, ids=["acme"], verify=False)
    assert r.status_code == 422
    assert app.get(SWITCH).json()["service_token_scope"]["source"] == "environment"
    assert _scope_audit(app) == []


def test_without_a_service_token_there_is_nothing_to_scope(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        assert c.get(SWITCH).json()["service_token_scope"] is None
        r = _put(c, all_connections=True, verify=False)
        assert r.status_code == 409


def test_the_service_token_cannot_scope_itself(monkeypatch) -> None:
    with agent_app(monkeypatch, **_FA, **ENV) as c:
        body = {"all_connections": True, "connection_ids": [], "verify": True}
        r = c.put(SCOPE, json=body, headers={**_PROXY, **SVC})
        assert r.status_code == 401
        operator = {**_PROXY, "Remote-User": "paul"}
        assert (
            c.get(SWITCH, headers=operator).json()["service_token_scope"]["source"] == "environment"
        )


def test_two_operators_storing_at_once_for_the_first_time_both_succeed(app) -> None:
    from hangar.config import get_settings
    from hangar.services import service_token_scope

    async def both() -> list[Any]:
        settings = get_settings()

        async def one(actor: str) -> Any:
            async with get_sessionmaker()() as session:
                return await service_token_scope.store(
                    session, settings, connection_ids=["acme"], verify=False, actor=actor
                )

        return await asyncio.gather(one("alice"), one("bob"), return_exceptions=True)

    results = run(both())
    assert not [r for r in results if isinstance(r, BaseException)], results
    assert len(_scope_audit(app)) == 1
    assert _whoami_connections(app) == ["acme"]


def test_the_posture_names_the_narrowing(app) -> None:
    assert _put(app, all_connections=False, ids=["acme"], verify=False).status_code == 200
    text = next(
        w["message"]
        for w in app.get("/api/v1/access").json()["warnings"]
        if w["code"] == "agent-service-token"
    )
    assert "across 1 chosen connection(s)" in text
    assert run(_all_connections())  # sanity: the fixture has repositories


# ------------------------------------------- review of PR #321: budgets, lock, posture, timing
def test_the_service_token_has_its_own_request_budget(monkeypatch) -> None:
    from hangar.auth.agent_tokens import RATE_LIMIT_REQUESTS
    from tests.integration.agent_support import issue

    with agent_app(monkeypatch, HANGAR_AGENT_PLATFORM_RATE_LIMIT="3", **ENV) as c:
        codes = [c.get(WHOAMI, headers=SVC).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]
        r = c.get(WHOAMI, headers=SVC)
        assert "HANGAR_AGENT_PLATFORM_RATE_LIMIT" in r.json()["detail"]["message"]
        assert "Retry-After" in r.headers
        # An issued token keeps the per-token budget, untouched by the service token's.
        token, _ = issue(c, ["gh-main"])
        assert all(c.get(WHOAMI, headers=bearer(token)).status_code == 200 for _ in range(5))
    assert RATE_LIMIT_REQUESTS == 120


def test_by_default_the_service_token_may_exceed_the_issued_token_budget(monkeypatch) -> None:
    from hangar.auth.agent_tokens import RATE_LIMIT_REQUESTS

    with agent_app(
        monkeypatch,
        peer="10.20.0.7",
        HANGAR_AGENT_AUTH="platform",
        HANGAR_AGENT_PLATFORM_PEERS="10.20.0.0/24",
        **ENV,
    ) as c:
        codes = {c.get(WHOAMI, headers=SVC).status_code for _ in range(RATE_LIMIT_REQUESTS + 5)}
        assert codes == {200}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("HANGAR_AGENT_PLATFORM_RATE_LIMIT", "0"),
        ("HANGAR_AGENT_PLATFORM_RATE_LIMIT", "10001"),
        ("HANGAR_AGENT_PLATFORM_RATE_LIMIT", "lots"),
        ("HANGAR_AGENT_SERVICE_TOKEN_VERIFY_BUDGET", "0"),
        ("HANGAR_AGENT_SERVICE_TOKEN_VERIFY_BUDGET", "201"),
    ],
)
def test_budget_settings_are_bounded(monkeypatch, name: str, value: str) -> None:
    from pydantic import ValidationError

    from hangar.config import Settings

    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings()


def test_the_verify_lock_makes_the_variable_final(monkeypatch) -> None:
    env = {
        **ENV,
        "HANGAR_AGENT_SERVICE_TOKEN_VERIFY": "false",
        "HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED": "true",
    }
    with agent_app(monkeypatch, **env) as c:
        scope = c.get(SWITCH).json()["service_token_scope"]
        assert scope["verify_locked"] is True and scope["verify"] is False
        r = _put(c, all_connections=True, verify=True)
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "service_token_verify_locked"
        assert _scope_audit(c) == []
        # The connections can still be scoped, with the locked value for verify.
        assert _put(c, all_connections=False, ids=["gh-main"], verify=False).status_code == 200
        assert _whoami_connections(c) == ["gh-main"]
        assert len(_scope_audit(c)) == 1
    # A verify choice stored before the lock is ignored while it is set.
    monkeypatch.delenv("HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED")
    with agent_app(monkeypatch, **ENV) as c:
        assert _put(c, all_connections=True, verify=True).status_code == 200
        assert "verify" in c.get(WHOAMI, headers=SVC).json()["scopes"]
    with agent_app(monkeypatch, **env) as c:
        assert c.get(WHOAMI, headers=SVC).json()["scopes"] == ["findings:read"]
        assert tools_list(c, SERVICE_TOKEN) == READ_TOOLS
        assert c.get(SWITCH).json()["service_token_verify"] is False


def test_the_posture_says_an_unreadable_scope_fails_closed(monkeypatch) -> None:
    with agent_app(monkeypatch, **ENV) as c:
        run(_store_raw("garbage"))
        text = next(
            w["message"]
            for w in c.get("/api/v1/access").json()["warnings"]
            if w["code"] == "agent-service-token"
        )
        assert "unreadable" in text and "fails closed" in text
        assert "across NO connection" in text


def test_platform_posture_is_shown_while_the_channel_is_off(monkeypatch) -> None:
    with agent_app(
        monkeypatch,
        peer="10.20.0.7",
        HANGAR_AGENT_AUTH="platform",
        HANGAR_AGENT_PLATFORM_PEERS="10.20.0.0/24",
        **ENV,
    ) as c:
        c.put(SWITCH, json={"enabled": False})
        warnings = {w["code"]: w["message"] for w in c.get("/api/v1/access").json()["warnings"]}
        assert "agent-auth-platform" in warnings
        assert "refused too" in warnings["agent-auth-platform"]
        # Outsiders can no longer reach the agent paths (FR-004d), so the old advice to give the
        # platform an address of its own via HANGAR_FORWARDED_ALLOW_IPS became the peer rule.
        assert "HANGAR_AGENT_PLATFORM_PEERS" in warnings["agent-auth-platform"]
        assert "HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED is off" in warnings["agent-auth-platform"]
        assert "agent-access" not in warnings


def test_the_service_token_is_compared_as_fixed_length_digests(monkeypatch) -> None:
    import hmac

    from hangar.auth import agent_tokens
    from hangar.config import Settings

    seen: list[tuple[int, int]] = []
    real = hmac.compare_digest

    def spy(a: Any, b: Any) -> bool:
        seen.append((len(a), len(b)))
        return real(a, b)

    monkeypatch.setattr(agent_tokens.hmac, "compare_digest", spy)
    settings = Settings(agent_service_token=SERVICE_TOKEN)
    assert agent_tokens.is_service_token(SERVICE_TOKEN, settings)
    assert not agent_tokens.is_service_token("x", settings)
    assert not agent_tokens.is_service_token(SERVICE_TOKEN + "y" * 500, settings)
    assert seen == [(32, 32)] * 3
