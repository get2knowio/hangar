"""The read-only service token (``HANGAR_AGENT_SERVICE_TOKEN``) for an MCP front end.

One long-lived bearer secret set by the host operator, so an MCP front end or other trusted
service can reach ``/mcp`` without an operator-issued token per user. It must be no wider a door
than an agent token (Constitution III, non-negotiable):

- accepted exactly where agent tokens are (``/mcp`` and ``/api/v1/agent/``, the same middleware
  branch, the same forward-auth proxy checks) and nowhere else;
- compared in constant time; a near miss is refused like any bad token;
- ``findings:read`` only by default; ``verify`` (a fresh provider read that rewrites the stored
  evaluation) only with ``HANGAR_AGENT_SERVICE_TOKEN_VERIFY=true``, and then under its own budget
  on top of the per-repo bounds; never ``fix:pr``, even with ``HANGAR_AGENT_FIX_PR=true``;
- governed by the agent-access switch (403 ``agent_access_disabled`` while off or locked off);
- never logged, and never shown: the API reports only ``service_token_configured``.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from structlog.testing import capture_logs

from hangar.auth.agent_tokens import (
    SERVICE_TOKEN_ID,
    SERVICE_TOKEN_SCOPES,
    SERVICE_TOKEN_VERIFY_SCOPES,
)
from hangar.config import Settings, set_settings
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AgentTokenRow, AgentVerificationRow, ConnectionRow
from tests.integration.agent_support import agent_app, bearer, issue, run
from tests.integration.test_mcp_http import (
    _FA,
    _OIDC,
    _PROXY,
    ALL_TOOLS,
    _cookie,
    call,
    err,
    ok,
    rpc,
    tools_list,
)

SERVICE_TOKEN = "svc-Tk_" + "7f3Q9xLm2Ra8" * 3  # 43 printable ASCII characters
ENV = {"HANGAR_AGENT_SERVICE_TOKEN": SERVICE_TOKEN}
VERIFY_ENV = {**ENV, "HANGAR_AGENT_SERVICE_TOKEN_VERIFY": "true"}
READ_TOOLS = ALL_TOOLS[:3]  # every tool but hangar_verify_fix
SVC = bearer(SERVICE_TOKEN)
WHOAMI = "/api/v1/agent/whoami"
SWITCH = "/api/v1/access/agent-access"
TOKENS = "/api/v1/access/agent-tokens"
CID, RID = "gh-main", "get2know-web"
FINDINGS = f"/api/v1/agent/repos/{CID}/{RID}/findings"
VERIFY = f"/api/v1/agent/repos/{CID}/{RID}/verifications"


def _findings_args() -> dict[str, str]:
    return {"connection_id": CID, "repo_id": RID}


async def _connection_ids() -> list[str]:
    async with get_sessionmaker()() as s:
        return sorted((await s.execute(select(ConnectionRow.id))).scalars())


async def _verification_tokens() -> list[str]:
    async with get_sessionmaker()() as s:
        return list((await s.execute(select(AgentVerificationRow.token_id))).scalars())


async def _issued_token_count() -> int:
    async with get_sessionmaker()() as s:
        return len((await s.execute(select(AgentTokenRow.id))).scalars().all())


@pytest.fixture
def app(monkeypatch):
    with agent_app(monkeypatch, **ENV) as c:
        yield c


# ------------------------------------------------------------------ accepted
def test_the_service_token_opens_mcp_with_the_read_tools(app) -> None:
    # The read tools; by default not verify, and never the write tool.
    assert tools_list(app, SERVICE_TOKEN) == READ_TOOLS
    page = ok(call(app, SERVICE_TOKEN, "hangar_list_findings", _findings_args()))
    assert page["repo_id"] == RID and page["connection_id"] == CID
    # The same answer as the REST agent surface.
    r = app.get(FINDINGS, headers=SVC)
    assert r.status_code == 200, r.text
    assert r.json()["evaluation_id"] == page["evaluation_id"]


def test_whoami_names_the_service_principal_and_every_connection(app) -> None:
    r = app.get(WHOAMI, headers=SVC)
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["token_id"] == SERVICE_TOKEN_ID == "service-token"
    assert me["scopes"] == ["findings:read"]
    assert me["expires_at"] is None  # no fabricated expiry: it has none
    assert me["repos"] is None
    assert sorted(c["connection_id"] for c in me["connections"]) == run(_connection_ids())
    assert len(me["connections"]) >= 2
    assert me["tools"] == READ_TOOLS
    assert SERVICE_TOKEN not in r.text


def test_service_calls_are_attributed_to_the_service_principal(monkeypatch) -> None:
    with agent_app(monkeypatch, **VERIFY_ENV) as c:
        r = c.post(VERIFY, json={"check_ids": ["security_md"]}, headers=SVC)
        assert r.status_code == 202, r.text
        assert run(_verification_tokens()) == [SERVICE_TOKEN_ID]


def test_the_service_scope_sets_never_hold_fix_pr() -> None:
    from hangar.agent_contract import AgentScope

    assert SERVICE_TOKEN_SCOPES == {AgentScope.findings_read}
    assert SERVICE_TOKEN_VERIFY_SCOPES == {AgentScope.findings_read, AgentScope.verify}
    assert AgentScope.fix_pr not in SERVICE_TOKEN_VERIFY_SCOPES


# ------------------------------------------------- verify is opt-in (review of PR #308)
def test_verify_is_refused_by_default(app) -> None:
    # A verification is a fresh provider read that rewrites the stored evaluation; the service
    # token reaches every connection, so it may not ask for one unless the host operator opts in.
    assert app.get(SWITCH).json()["service_token_verify"] is False
    r = app.post(VERIFY, json={"check_ids": ["security_md"]}, headers=SVC)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "missing_scope"
    e = err(
        call(
            app,
            SERVICE_TOKEN,
            "hangar_verify_fix",
            {**_findings_args(), "check_ids": ["security_md"]},
        )
    )
    assert e["code"] == "missing_scope"
    assert run(_verification_tokens()) == []


def test_verify_opt_in_adds_the_verify_scope_and_tool(monkeypatch) -> None:
    with agent_app(monkeypatch, **VERIFY_ENV) as c:
        assert c.get(SWITCH).json()["service_token_verify"] is True
        me = c.get(WHOAMI, headers=SVC).json()
        assert me["scopes"] == ["findings:read", "verify"]
        assert me["tools"] == ALL_TOOLS == tools_list(c, SERVICE_TOKEN)
        text = next(
            w["message"]
            for w in c.get("/api/v1/access").json()["warnings"]
            if w["code"] == "agent-service-token"
        )
        assert "HANGAR_AGENT_SERVICE_TOKEN_VERIFY=true" in text and "provider read" in text


def test_verify_opt_in_without_the_service_token_changes_nothing(monkeypatch) -> None:
    with agent_app(monkeypatch, HANGAR_AGENT_SERVICE_TOKEN_VERIFY="true") as c:
        s = c.get(SWITCH).json()
        assert s["service_token_configured"] is False and s["service_token_verify"] is False


# ------------------------------------------------------------- never fix:pr
def test_fix_pr_is_refused_even_with_agent_fix_prs_on(monkeypatch) -> None:
    with agent_app(monkeypatch, HANGAR_AGENT_FIX_PR="true", **ENV) as c:
        assert "hangar_open_fix_pr" not in tools_list(c, SERVICE_TOKEN)
        assert "hangar_open_fix_pr" not in c.get(WHOAMI, headers=SVC).json()["tools"]
        e = err(
            call(
                c,
                SERVICE_TOKEN,
                "hangar_open_fix_pr",
                {**_findings_args(), "check_id": "security_md", "plan_id": "x" * 40},
            )
        )
        assert e["code"] == "missing_scope"
        r = c.post(
            f"/api/v1/agent/repos/{CID}/{RID}/checks/security_md/fix-pr",
            json={"plan_id": "x" * 40},
            headers=SVC,
        )
        assert r.status_code == 403 and r.json()["detail"]["code"] == "missing_scope"
        # No plan id is ever minted for it either.
        ev = c.get(FINDINGS, headers=SVC).json()["evaluation_id"]
        plan = c.get(
            f"/api/v1/agent/repos/{CID}/{RID}/checks/security_md/plan",
            params={"evaluation_id": ev},
            headers=SVC,
        )
        assert plan.status_code == 200, plan.text
        assert plan.json()["plan_id"] is None


# ---------------------------------------------------------- the channel switch
def test_switching_agent_access_off_suspends_the_service_token(app) -> None:
    assert app.get(SWITCH).json()["service_token_configured"] is True
    assert app.put(SWITCH, json={"enabled": False}).status_code == 200
    for r in (rpc(app, "tools/list", token=SERVICE_TOKEN), app.get(WHOAMI, headers=SVC)):
        assert r.status_code == 403
        assert r.json()["detail"]["code"] == "agent_access_disabled"
    assert app.put(SWITCH, json={"enabled": True}).status_code == 200
    assert app.get(WHOAMI, headers=SVC).status_code == 200


def test_a_locked_off_channel_refuses_the_service_token(monkeypatch) -> None:
    monkeypatch.setenv("HANGAR_AGENT_ACCESS", "false")
    monkeypatch.setenv("HANGAR_AGENT_ACCESS_LOCKED", "true")
    monkeypatch.setenv("HANGAR_AGENT_SERVICE_TOKEN", SERVICE_TOKEN)
    set_settings(Settings())
    from hangar.main import create_app

    with TestClient(create_app()) as c:
        r = rpc(c, "tools/list", token=SERVICE_TOKEN)
        assert r.status_code == 403
        detail = r.json()["detail"]
        assert detail["code"] == "agent_access_disabled"
        assert "HANGAR_AGENT_ACCESS_LOCKED" in detail["action"]
        assert c.get(SWITCH).json()["service_token_configured"] is True


def test_service_token_configured_is_false_when_unset(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        s = c.get(SWITCH).json()
        assert s["service_token_configured"] is False
        # Unset means not accepted: any bearer is just a bad token.
        r = c.get(WHOAMI, headers=SVC)
        assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_token"


# ------------------------------------------------------------- bad bearers
@pytest.mark.parametrize(
    "presented",
    [
        SERVICE_TOKEN[:-1] + ("A" if SERVICE_TOKEN[-1] != "A" else "B"),  # one char off
        SERVICE_TOKEN[:-1],  # a prefix
        SERVICE_TOKEN + "x",  # an extension
        SERVICE_TOKEN.upper(),
        "short",
        "svc-Tk_" + "é" * 36,  # non-ASCII never raises, never matches
    ],
    ids=["one-off", "prefix", "extension", "case", "short", "non-ascii"],
)
def test_a_wrong_service_token_is_refused(app, presented: str) -> None:
    # Raw bytes, so a non-ASCII value reaches Hangar as the client sent it.
    header: Any = {"Authorization": ("Bearer " + presented).encode()}
    for r in (app.get(WHOAMI, headers=header), rpc(app, "tools/list", headers=header)):
        assert r.status_code == 401, presented
        assert r.json()["detail"]["code"] == "invalid_token"


def test_the_service_token_only_counts_as_a_bearer(app) -> None:
    for headers in (
        {"Authorization": f"Basic {SERVICE_TOKEN}"},
        {"Authorization": SERVICE_TOKEN},
        {"X-Api-Key": SERVICE_TOKEN},
    ):
        assert app.get(WHOAMI, headers=headers).status_code == 401
    r = rpc(app, "tools/list", url=f"/mcp?access_token={SERVICE_TOKEN}")
    assert r.status_code == 401


# --------------------------------------------- coexists with issued tokens
def test_issued_agent_tokens_keep_working_alongside(app) -> None:
    token, _ = issue(app, ["gh-main"])
    me = app.get(WHOAMI, headers=bearer(token)).json()
    assert me["token_id"].startswith("at_") and me["expires_at"] is not None
    assert [c["connection_id"] for c in me["connections"]] == ["gh-main"]
    assert tools_list(app, token) == ALL_TOOLS[:3]
    assert app.get(WHOAMI, headers=SVC).json()["token_id"] == SERVICE_TOKEN_ID


# ------------------------------------- never on non-agent routes (no admin)
_OPERATOR_ROUTES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", TOKENS, None),
    ("POST", TOKENS, {"name": "x", "connection_ids": ["gh-main"]}),
    ("DELETE", f"{TOKENS}/at_000000000000", None),
    ("GET", SWITCH, None),
    ("PUT", SWITCH, {"enabled": False}),
    ("GET", "/api/v1/access", None),
    ("GET", "/api/v1/fleet/overview", None),
    ("GET", "/api/v1/providers", None),
    ("GET", "/mcp/", None),
]


def _send(c: TestClient, method: str, path: str, body: Any, headers: dict[str, str]) -> Any:
    return c.request(method, path, json=body, headers=headers)


def test_forward_auth_operator_routes_refuse_the_service_token(monkeypatch) -> None:
    with agent_app(monkeypatch, **_FA, **ENV) as c:
        for method, path, body in _OPERATOR_ROUTES:
            # Through the proxy but without the operator's identity: the token is not one.
            r = _send(c, method, path, body, {**_PROXY, **SVC})
            assert r.status_code == 401, (method, path, r.text)
            assert r.json()["detail"] == "missing forward-auth identity header"
            # Straight to Hangar: the untrusted peer is refused before anything else.
            r = _send(c, method, path, body, SVC)
            assert r.status_code == 403, (method, path)
        operator = {**_PROXY, "Remote-User": "paul"}
        # Nothing changed: no token issued, the switch is still on.
        assert run(_issued_token_count()) == 0
        assert c.get(SWITCH, headers=operator).json()["enabled"] is True


def test_oidc_operator_routes_refuse_the_service_token(monkeypatch) -> None:
    with agent_app(monkeypatch, **_OIDC, **ENV) as c:
        for method, path, body in _OPERATOR_ROUTES:
            r = _send(c, method, path, body, SVC)
            assert r.status_code == 401, (method, path, r.text)
            assert r.json()["detail"] == "authentication required"
        assert run(_issued_token_count()) == 0
        # …while the agent paths accept it, and a session cookie alone still does not.
        assert tools_list(c, SERVICE_TOKEN) == READ_TOOLS
        session = {"actor": "alice@example.com", "sub": "u-1", "groups": ["ops"]}
        r = c.get(WHOAMI, headers=_cookie({**session, "exp": 9_999_999_999}))
        assert r.status_code == 401


# --------------------------------------------- forward-auth parity on /mcp
def test_forward_auth_applies_the_agent_proxy_rules(monkeypatch) -> None:
    with agent_app(monkeypatch, **_FA, **ENV) as c:
        assert tools_list(c, SERVICE_TOKEN, headers=_PROXY) == READ_TOOLS
        assert c.get(WHOAMI, headers={**_PROXY, **SVC}).status_code == 200
        # Not via the trusted proxy: refused like an agent token.
        r = rpc(c, "tools/list", token=SERVICE_TOKEN)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "untrusted_peer"
        # A proxy-asserted identity that is not the operator: refused even with the token.
        r = rpc(c, "tools/list", token=SERVICE_TOKEN, headers={**_PROXY, "Remote-User": "eve"})
        assert r.status_code == 403 and r.json()["detail"]["code"] == "identity_mismatch"


# ---------------------------------------------------------- never logged
def test_the_service_token_never_reaches_a_log_line(app) -> None:
    with capture_logs() as logs:
        assert app.get(WHOAMI, headers=SVC).status_code == 200
        assert tools_list(app, SERVICE_TOKEN) == READ_TOOLS
        app.get(WHOAMI, headers=bearer(SERVICE_TOKEN + "x"))  # a rejected near miss
        app.get("/api/v1/fleet/overview", headers=SVC)
    assert logs, "expected the requests to log something"
    assert all(SERVICE_TOKEN not in repr(e) for e in logs)
    assert any(e.get("event") == "agent.token_rejected" for e in logs)

    # Defence in depth: a line that did echo it (an error quoting its input) is redacted.
    from hangar.logging_redaction import REDACTED, redact_processor

    event = redact_processor(None, "warning", {"event": "x", "detail": f"bad {SERVICE_TOKEN}"})
    assert event["detail"] == f"bad {REDACTED}"


def test_posture_reports_the_service_token_while_the_channel_is_on(app) -> None:
    warnings = app.get("/api/v1/access").json()["warnings"]
    text = next(w["message"] for w in warnings if w["code"] == "agent-service-token")
    assert "read-only" in text and "fix:pr" in text and "restart" in text
    assert SERVICE_TOKEN not in text
    app.put(SWITCH, json={"enabled": False})
    codes = {w["code"] for w in app.get("/api/v1/access").json()["warnings"]}
    assert "agent-service-token" not in codes


# ------------------------------ verification bounds for the service token (review of PR #308)
async def _repos() -> list[tuple[str, str]]:
    from hangar.persistence.models import RepoRow

    async with get_sessionmaker()() as s:
        rows = (
            await s.execute(select(RepoRow).order_by(RepoRow.connection_id, RepoRow.id))
        ).scalars()
        return [(r.connection_id, r.id) for r in rows]


def _verify(c: TestClient, token: str, cid: str = CID, rid: str = RID) -> Any:
    return c.post(
        f"/api/v1/agent/repos/{cid}/{rid}/verifications",
        json={"check_ids": ["security_md"]},
        headers=bearer(token),
    )


def test_a_service_verification_does_not_cool_the_repo_down_for_issued_tokens(monkeypatch) -> None:
    # Before the fix, one front-end verification put the repository in the shared 60 s cooldown
    # for every issued token, so the front end could keep the fleet in cooldown.
    with agent_app(monkeypatch, **VERIFY_ENV) as c:
        tok, _ = issue(c, ["gh-main"], scopes=["findings:read", "verify"])
        assert _verify(c, SERVICE_TOKEN).status_code == 202
        r = _verify(c, tok)
        assert r.status_code == 202, r.text


def test_the_service_token_still_honours_the_per_repo_cooldown(monkeypatch) -> None:
    with agent_app(monkeypatch, **VERIFY_ENV) as c:
        tok, _ = issue(c, ["gh-main"], scopes=["findings:read", "verify"])
        # Its own verification cools the repo down for itself…
        assert _verify(c, SERVICE_TOKEN).status_code == 202
        r = _verify(c, SERVICE_TOKEN)
        assert r.status_code == 429 and r.json()["detail"]["code"] == "rate_limited"
        assert "Retry-After" in r.headers
        # …and an issued token's verification still cools it down for everyone.
        assert _verify(c, tok).status_code == 202
        r = _verify(c, SERVICE_TOKEN)
        assert r.status_code == 429 and r.json()["detail"]["code"] == "rate_limited"
        assert "verification_id" not in r.json()["detail"]  # the latest is not its own
        # The anti-abuse bound between issued tokens is unchanged.
        tok2, _ = issue(c, ["gh-main"], scopes=["findings:read", "verify"])
        assert _verify(c, tok2).status_code == 429


def test_the_service_token_has_its_own_verification_budget(monkeypatch) -> None:
    from hangar.services import verification

    monkeypatch.setattr(verification, "SERVICE_TOKEN_VERIFY_BUDGET", 3)
    with agent_app(monkeypatch, **VERIFY_ENV) as c:
        tok, _ = issue(c, run(_connection_ids()), scopes=["findings:read", "verify"])
        repos = run(_repos())
        assert len(repos) > 4
        # Different repositories, so no per-repo bound applies: only the budget.
        codes = [_verify(c, SERVICE_TOKEN, cid, rid).status_code for cid, rid in repos[:3]]
        assert codes == [202, 202, 202]
        cid, rid = repos[3]
        r = _verify(c, SERVICE_TOKEN, cid, rid)
        assert r.status_code == 429, r.text
        assert r.json()["detail"]["code"] == "rate_limited"
        assert "service token" in r.json()["detail"]["message"]
        assert (
            1
            <= int(r.headers["Retry-After"])
            <= verification.SERVICE_TOKEN_VERIFY_WINDOW_SECONDS + 1
        )
        # The budget is the service token's alone: an issued token verifies that repo.
        assert _verify(c, tok, cid, rid).status_code == 202


def test_verifications_in_flight_are_capped_instance_wide(monkeypatch) -> None:
    from hangar.services import verification

    async def never_finishes(vid: str) -> None:  # leave the row pending; no provider read
        return None

    monkeypatch.setattr(verification, "run_verification", never_finishes)
    with agent_app(monkeypatch, **VERIFY_ENV) as c:
        tok, _ = issue(c, run(_connection_ids()), scopes=["findings:read", "verify"])
        repos = run(_repos())
        cap = verification.MAX_CONCURRENT_VERIFICATIONS
        assert len(repos) > cap
        for cid, rid in repos[:cap]:
            assert _verify(c, tok, cid, rid).status_code == 202
        cid, rid = repos[cap]
        for token in (tok, SERVICE_TOKEN):  # whoever asks
            r = _verify(c, token, cid, rid)
            assert r.status_code == 429, r.text
            assert r.json()["detail"]["code"] == "rate_limited"
            assert r.headers["Retry-After"] == str(verification.POLL_AFTER_SECONDS)
