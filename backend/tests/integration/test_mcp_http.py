"""Hangar's MCP server over in-app streamable HTTP at ``/mcp`` (spec 016).

Constitution III (non-negotiable): ``/mcp`` is the same door as ``/api/v1/agent/`` — the same
middleware branch, the same token checks in every access mode, the same per-token budget — and
nothing about it is weaker. Each refusal here is asserted to happen BEFORE any tool code runs.
The tools are asserted to return exactly what the REST agent API returns for the same evaluation,
and the official MCP SDK client is driven end to end against a live uvicorn (the stdio adapter's
suite, ``test_mcp_stdio.py``, is retired into this file).

Set ``HANGAR_WRITE_TRANSCRIPT=1`` to regenerate the sanitized transcript at
``specs/016-mcp-http/contracts/transcript.md``.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import func, select

from hangar.auth.agent_tokens import RateLimiter
from hangar.config import Settings, set_settings
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AgentTokenRow, AgentVerificationRow
from tests.integration.agent_support import LiveHangar, agent_app, bearer, issue, run
from tests.integration.test_agent_findings import _add_connection, _repo

ROOT = Path(__file__).resolve().parents[3]
TRANSCRIPT = ROOT / "specs" / "016-mcp-http" / "contracts" / "transcript.md"

MCP = "/mcp"
ACCEPT = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
ALL_TOOLS = [
    "hangar_resolve_repo",
    "hangar_list_findings",
    "hangar_get_fix_plan",
    "hangar_verify_fix",
]


# ------------------------------------------------------------------ helpers
def rpc(
    c: TestClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    token: str | None = None,
    headers: dict[str, str] | None = None,
    url: str = MCP,
) -> Any:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    h = {**ACCEPT, **(bearer(token) if token else {}), **(headers or {})}
    return c.post(url, json=body, headers=h)


def tools_list(c: TestClient, token: str, **kw: Any) -> list[str]:
    r = rpc(c, "tools/list", token=token, **kw)
    assert r.status_code == 200, r.text
    return [t["name"] for t in r.json()["result"]["tools"]]


def call(c: TestClient, token: str, name: str, args: dict[str, Any], **kw: Any) -> dict:
    r = rpc(c, "tools/call", {"name": name, "arguments": args}, token=token, **kw)
    assert r.status_code == 200, r.text
    return r.json()["result"]


def ok(result: dict) -> dict:
    assert result["isError"] is False, result
    return result["structuredContent"]


def err(result: dict) -> dict:
    assert result["isError"] is True, result
    return result["structuredContent"]


async def _token_set(token_id: str, **fields: Any) -> None:
    async with get_sessionmaker()() as s:
        row = await s.get(AgentTokenRow, token_id)
        assert row is not None
        for k, v in fields.items():
            setattr(row, k, v)
        await s.commit()


async def _verification_count() -> int:
    async with get_sessionmaker()() as s:
        return int(
            (await s.execute(select(func.count()).select_from(AgentVerificationRow))).scalar()
        )


@pytest.fixture
def app(monkeypatch):
    with agent_app(monkeypatch) as c:
        yield c


@pytest.fixture
def tool_spy(monkeypatch) -> list[str]:
    """Records every tool dispatch; a refusal must leave it empty."""
    from hangar.mcp import server

    seen: list[str] = []
    real = server.call

    async def spy(principal, name, arguments):  # type: ignore[no-untyped-def]
        seen.append(name)
        return await real(principal, name, arguments)

    monkeypatch.setattr(server, "call", spy)
    return seen


def _list_findings_args() -> dict[str, str]:
    return {"connection_id": "gh-main", "repo_id": "get2know-web"}


# ============================================================ the door (US2)
def test_initialize_and_tools_list_with_a_valid_token(app) -> None:
    token, _ = issue(app, ["gh-main"], scopes=["findings:read", "verify"])
    r = rpc(
        app,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
        token=token,
    )
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    result = r.json()["result"]
    assert result["serverInfo"]["name"] == "hangar"
    assert "verified_pass" in result["instructions"]
    assert "mcp-session-id" not in {k.lower() for k in r.headers}  # stateless: no session
    assert tools_list(app, token) == ALL_TOOLS


@pytest.mark.parametrize(
    "auth",
    ["none", "nonsense", "unknown-id", "wrong-secret", "basic"],
)
def test_bad_or_missing_tokens_are_refused_before_any_tool_runs(app, tool_spy, auth) -> None:
    token, _ = issue(app, ["gh-main"])
    wrong_secret = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    headers = {
        "none": {},
        "nonsense": bearer("nonsense"),
        "unknown-id": bearer("hgr_at_ffffffffffff_" + "a" * 43),
        "wrong-secret": bearer(wrong_secret),
        "basic": {"Authorization": f"Basic {token}"},
    }[auth]
    r = rpc(
        app,
        "tools/call",
        {"name": "hangar_list_findings", "arguments": _list_findings_args()},
        headers=headers,
    )
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "invalid_token"
    assert token not in r.text
    assert tool_spy == []


def test_a_token_in_the_url_is_never_honoured(app, tool_spy) -> None:
    token, _ = issue(app, ["gh-main"])
    for query in (f"?access_token={token}", f"?token={token}", f"?authorization=Bearer%20{token}"):
        r = rpc(app, "tools/list", url=MCP + query)
        assert r.status_code == 401, query
        assert r.json()["detail"]["code"] == "invalid_token"
    assert tool_spy == []


def test_revoked_and_expired_tokens_are_refused(app, tool_spy) -> None:
    token, info = issue(app, ["gh-main"])
    assert tools_list(app, token) == ALL_TOOLS[:3]
    assert app.delete(f"/api/v1/access/agent-tokens/{info['id']}").status_code == 200
    r = rpc(
        app,
        "tools/call",
        {"name": "hangar_list_findings", "arguments": _list_findings_args()},
        token=token,
    )
    assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_token"

    token2, info2 = issue(app, ["gh-main"])
    run(_token_set(info2["id"], expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    r = rpc(app, "tools/list", token=token2)
    assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_token"
    assert tool_spy == []


def test_agent_access_off_refuses_mcp(client, tool_spy) -> None:
    r = rpc(client, "tools/list", token="hgr_at_000000000000_" + "a" * 43)
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "agent_access_disabled"
    r = rpc(client, "initialize", {})
    assert r.status_code == 403
    assert tool_spy == []


def test_a_disabled_mode_token_dies_when_protection_is_enabled(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        token, _ = issue(c, ["gh-main"])
    monkeypatch.setenv("HANGAR_ACCESS_MODE", "forward-auth")
    monkeypatch.setenv("HANGAR_FORWARD_AUTH_ALLOWED_USER", "paul")
    monkeypatch.setenv("HANGAR_TRUSTED_PROXY_SECRET", "s" * 40)
    set_settings(Settings())
    from hangar.main import create_app

    with TestClient(create_app()) as c2:
        r = rpc(c2, "tools/list", token=token, headers={"X-Hangar-Proxy-Secret": "s" * 40})
        assert r.status_code == 401


# --------------------------------------------------------------- forward-auth
_FA = {
    "HANGAR_ACCESS_MODE": "forward-auth",
    "HANGAR_FORWARD_AUTH_ALLOWED_USER": "paul",
    "HANGAR_TRUSTED_PROXY_SECRET": "p" * 40,
}
_PROXY = {"X-Hangar-Proxy-Secret": "p" * 40}


def test_forward_auth_mcp_requires_the_trusted_proxy_and_the_token(monkeypatch, tool_spy) -> None:
    with agent_app(monkeypatch, **_FA) as c:
        token, _ = issue(c, ["gh-main"], headers={**_PROXY, "Remote-User": "paul"})
        # Through the proxy with the token: admitted.
        assert tools_list(c, token, headers=_PROXY) == ALL_TOOLS[:3]
        args = {"name": "hangar_list_findings", "arguments": _list_findings_args()}
        # A valid token straight to Hangar (not via the proxy): refused like any UI request.
        r = rpc(c, "tools/call", args, token=token)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "untrusted_peer"
        # A proxy-asserted identity that is not the operator: refused even with the token.
        r = rpc(c, "tools/call", args, token=token, headers={**_PROXY, "Remote-User": "mallory"})
        assert r.status_code == 403 and r.json()["detail"]["code"] == "identity_mismatch"
        # The operator's own forwarded identity without a token does not open /mcp.
        r = rpc(c, "tools/call", args, headers={**_PROXY, "Remote-User": "paul"})
        assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_token"
        assert tool_spy == []


def test_only_the_exact_mcp_path_is_the_agent_branch(monkeypatch) -> None:
    """``/mcp/`` and ``/mcp/x`` are operator routes: a token is not a credential there."""
    with agent_app(monkeypatch, **_FA) as c:
        token, _ = issue(c, ["gh-main"], headers={**_PROXY, "Remote-User": "paul"})
        for path in ("/mcp/", "/mcp/x", "/mcpx", "/api/v1/mcp"):
            r = rpc(c, "tools/list", token=token, headers=_PROXY, url=path)
            # The operator branch wants the proxy identity; the token alone is not enough.
            assert r.status_code == 401, path
            assert r.json()["detail"] == "missing forward-auth identity header", path


# ----------------------------------------------------------------------- oidc
_OIDC_SECRET = "test-session-signing-secret-at-least-32-chars"
_OIDC = {
    "HANGAR_ACCESS_MODE": "oidc",
    "HANGAR_OIDC_ISSUER": "https://idp.example.com",
    "HANGAR_OIDC_CLIENT_ID": "hangar",
    "HANGAR_OIDC_CLIENT_SECRET": "shh",
    "HANGAR_SESSION_SECRET": _OIDC_SECRET,
    "HANGAR_OIDC_ALLOWED_GROUPS": "ops",
    "HANGAR_SESSION_COOKIE_SECURE": "false",
}


def _cookie(payload: dict) -> dict[str, str]:
    import base64

    import itsdangerous

    signer = itsdangerous.TimestampSigner(_OIDC_SECRET)
    data = base64.b64encode(json.dumps(payload).encode())
    return {"Cookie": f"hangar_session={signer.sign(data).decode()}"}


def test_oidc_session_cookie_alone_never_authorizes_mcp(monkeypatch, tool_spy) -> None:
    session = {
        "actor": "alice@example.com",
        "sub": "u-1",
        "groups": ["ops"],
        "exp": time.time() + 3600,
    }
    with agent_app(monkeypatch, **_OIDC) as c:
        token, _ = issue(c, ["gh-main"], headers=_cookie(session))
        # The cookie opens operator routes…
        assert c.get("/api/v1/me", headers=_cookie(session)).status_code == 200
        # …but never /mcp.
        r = rpc(c, "tools/list", headers=_cookie(session))
        assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_token"
        r = rpc(
            c,
            "tools/call",
            {"name": "hangar_list_findings", "arguments": _list_findings_args()},
            headers=_cookie(session),
        )
        assert r.status_code == 401
        assert tool_spy == []
        # The token is the credential.
        assert tools_list(c, token) == ALL_TOOLS[:3]
    # Issuer's group leaves the allowlist: the token dies on /mcp too.
    with agent_app(monkeypatch, **{**_OIDC, "HANGAR_OIDC_ALLOWED_GROUPS": "admins"}) as c2:
        assert rpc(c2, "tools/list", token=token).status_code == 401


def test_browser_origin_requests_are_refused(app, tool_spy) -> None:
    token, _ = issue(app, ["gh-main"])
    for origin in ("https://evil.example", "http://localhost:5173", "null"):
        r = rpc(app, "tools/list", token=token, headers={"Origin": origin})
        assert r.status_code == 403, origin
        assert r.json()["detail"]["code"] == "untrusted_peer"
    assert tool_spy == []


# ============================================================ scope (US1)
def test_a_read_only_token_neither_sees_nor_runs_verify(app) -> None:
    token, _ = issue(app, ["gh-main"])
    assert "hangar_verify_fix" not in tools_list(app, token)
    before = run(_verification_count())
    e = err(
        call(
            app,
            token,
            "hangar_verify_fix",
            {"connection_id": "gh-main", "repo_id": "get2know-web", "check_ids": ["security_md"]},
        )
    )
    assert e["code"] == "missing_scope"
    # Polling by id is the same scope.
    e = err(
        call(
            app,
            token,
            "hangar_verify_fix",
            {
                "connection_id": "gh-main",
                "repo_id": "get2know-web",
                "check_ids": ["security_md"],
                "verification_id": "vf_0000000000000000",
            },
        )
    )
    assert e["code"] == "missing_scope"
    assert run(_verification_count()) == before


def test_a_verify_only_token_sees_and_runs_only_verify(app) -> None:
    # Issuance always grants findings:read; a stored scope set without it (an older row, or a
    # future narrower token) must still be filtered and enforced per scope.
    token, info = issue(app, ["gh-main"], scopes=["verify"])
    run(_token_set(info["id"], scopes=["verify"]))
    assert tools_list(app, token) == ["hangar_verify_fix"]
    e = err(call(app, token, "hangar_list_findings", _list_findings_args()))
    assert e["code"] == "missing_scope"


def test_unknown_tools_and_bad_arguments_are_structured_errors(app) -> None:
    token, _ = issue(app, ["gh-main"], scopes=["findings:read", "verify"])
    assert err(call(app, token, "hangar_delete_repo", {}))["code"] == "unknown_tool"
    # The write tool (spec 012) exists, so bad arguments are refused as such; this token has no
    # fix:pr scope, so well-formed ones are refused for the scope before anything runs.
    assert err(call(app, token, "hangar_open_fix_pr", {}))["code"] == "invalid_arguments"
    fix = {"connection_id": "gh-main", "repo_id": "get2know-web", "check_id": "x", "plan_id": "p"}
    assert err(call(app, token, "hangar_open_fix_pr", fix))["code"] == "missing_scope"
    for args in (
        {"connection_id": "gh-main", "repo_id": "get2know-web", "limit": 1000},
        {"connection_id": "gh-main", "repo_id": "get2know-web", "extra": 1},
        {"connection_id": "gh-main"},
    ):
        assert err(call(app, token, "hangar_list_findings", args))["code"] == "invalid_arguments"
    # An identifier is data, never a path: it cannot reach another route.
    e = err(
        call(
            app,
            token,
            "hangar_list_findings",
            {"connection_id": "gh-main", "repo_id": "../access/agent-tokens"},
        )
    )
    assert e["code"] == "repo_not_found"


def test_internal_errors_are_structured_and_never_echoed(app, monkeypatch) -> None:
    from hangar.services import agent_findings

    async def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("database password is hunter2")

    monkeypatch.setattr(agent_findings, "list_findings", boom)
    token, _ = issue(app, ["gh-main"])
    r = rpc(
        app,
        "tools/call",
        {"name": "hangar_list_findings", "arguments": _list_findings_args()},
        token=token,
    )
    assert r.status_code == 200
    e = err(r.json()["result"])
    assert e["code"] == "unexpected_response"
    assert "hunter2" not in r.text


# ======================================================= agreement with REST
def test_tool_results_equal_the_rest_agent_api(app) -> None:
    token, _ = issue(app, ["gh-main"], scopes=["findings:read", "verify"])
    H = bearer(token)

    remote = {"remote_url": "git@github.com:get2knowio/get2know-web.git"}
    rest = app.post("/api/v1/agent/resolve", json=remote, headers=H).json()
    assert ok(call(app, token, "hangar_resolve_repo", remote)) == rest

    for dets in (None, ["fail", "unknown", "suppressed"]):
        args: dict[str, Any] = _list_findings_args() | {"limit": 3}
        params: dict[str, Any] = {"limit": 3}
        if dets:
            args["determinations"] = dets
            params["determinations"] = ",".join(dets)
        rest = app.get(
            "/api/v1/agent/repos/gh-main/get2know-web/findings", params=params, headers=H
        ).json()
        mcp = ok(call(app, token, "hangar_list_findings", args))
        assert mcp == rest
        if rest.get("next_cursor"):
            nxt = app.get(
                "/api/v1/agent/repos/gh-main/get2know-web/findings",
                params={**params, "cursor": rest["next_cursor"]},
                headers=H,
            ).json()
            assert (
                ok(
                    call(
                        app, token, "hangar_list_findings", {**args, "cursor": rest["next_cursor"]}
                    )
                )
                == nxt
            )

    page = ok(call(app, token, "hangar_list_findings", _list_findings_args()))
    for check_id in [f["check_id"] for f in page["findings"]][:3]:
        rest = app.get(
            f"/api/v1/agent/repos/gh-main/get2know-web/checks/{check_id}/plan",
            params={"evaluation_id": page["evaluation_id"]},
            headers=H,
        ).json()
        mcp = ok(
            call(
                app,
                token,
                "hangar_get_fix_plan",
                {
                    **_list_findings_args(),
                    "check_id": check_id,
                    "evaluation_id": page["evaluation_id"],
                },
            )
        )
        assert mcp == rest

    # The same service errors, the same structured detail.
    rest = app.get("/api/v1/agent/repos/gh-main/nope/findings", headers=H)
    assert rest.status_code == 404
    assert (
        err(
            call(
                app, token, "hangar_list_findings", {"connection_id": "gh-main", "repo_id": "nope"}
            )
        )
        == rest.json()["detail"]
    )

    # A verification started over MCP completes in the background and reads the same as REST.
    started = ok(
        call(
            app, token, "hangar_verify_fix", {**_list_findings_args(), "check_ids": ["security_md"]}
        )
    )
    assert started["status"] == "pending"
    vid = started["verification_id"]
    v = started
    for _ in range(100):
        v = ok(
            call(
                app,
                token,
                "hangar_verify_fix",
                {**_list_findings_args(), "check_ids": ["security_md"], "verification_id": vid},
            )
        )
        if v["status"] != "pending":
            break
        time.sleep(0.05)
    assert (v["status"], v["outcome"], v["simulated"]) == ("completed", "not_verified", True)
    assert app.get(f"/api/v1/agent/verifications/{vid}", headers=H).json() == v
    # The cooldown is the service's, on both surfaces.
    e = err(
        call(
            app, token, "hangar_verify_fix", {**_list_findings_args(), "check_ids": ["security_md"]}
        )
    )
    assert e["code"] == "rate_limited"
    rest = app.post(
        "/api/v1/agent/repos/gh-main/get2know-web/verifications",
        json={"check_ids": ["security_md"]},
        headers=H,
    )
    assert rest.status_code == 429 and rest.json()["detail"]["code"] == "rate_limited"


def test_the_verify_body_rules_apply_over_mcp(app) -> None:
    token, _ = issue(app, ["gh-main"], scopes=["verify"])
    e = err(call(app, token, "hangar_verify_fix", {**_list_findings_args(), "check_ids": []}))
    assert e["code"] == "invalid_arguments"
    e = err(
        call(
            app,
            token,
            "hangar_verify_fix",
            {**_list_findings_args(), "check_ids": [f"c{i}" for i in range(33)]},
        )
    )
    assert e["code"] == "invalid_arguments"


# ===================================================== connection scope (US3)
def test_same_named_repos_across_connections_never_collide(app) -> None:
    run(_add_connection("acme", "acme", [_repo("api", fails=["security_md"])]))
    run(_add_connection("beta", "beta", [_repo("api", fails=["license"])]))
    token, _ = issue(app, ["acme"])
    r = ok(call(app, token, "hangar_resolve_repo", {"remote_url": "git@github.com:acme/api.git"}))
    assert (r["connection_id"], r["repo_id"]) == ("acme", "api")
    page = ok(call(app, token, "hangar_list_findings", {"connection_id": "acme", "repo_id": "api"}))
    assert [f["check_id"] for f in page["findings"]] == ["security_md"]
    # The other connection's same-named repo does not exist for this token.
    e = err(call(app, token, "hangar_list_findings", {"connection_id": "beta", "repo_id": "api"}))
    assert e["code"] == "repo_not_found"
    e = err(call(app, token, "hangar_resolve_repo", {"remote_url": "git@github.com:beta/api.git"}))
    assert e["code"] == "repo_not_found"

    both, _ = issue(app, ["acme", "beta"])
    page = ok(call(app, both, "hangar_list_findings", {"connection_id": "beta", "repo_id": "api"}))
    assert [f["check_id"] for f in page["findings"]] == ["license"]


# ================================================================ bounds (US3)
def test_oversize_bodies_batches_and_other_methods_are_refused(app, tool_spy) -> None:
    token, _ = issue(app, ["gh-main"])
    big = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "hangar_resolve_repo", "arguments": {"remote_url": "x" * (64 * 1024)}},
    }
    r = app.post(MCP, content=json.dumps(big), headers={**ACCEPT, **bearer(token)})
    assert r.status_code == 413
    batch = [{"jsonrpc": "2.0", "id": i, "method": "tools/list"} for i in range(3)]
    r = app.post(MCP, json=batch, headers={**ACCEPT, **bearer(token)})
    assert r.status_code == 400
    for method in ("GET", "DELETE", "PUT"):
        r = app.request(method, MCP, headers={**ACCEPT, **bearer(token)})
        assert r.status_code == 405, method
        assert r.headers["allow"] == "POST"
    assert tool_spy == []


def test_tool_results_over_the_cap_are_refused_not_truncated(app, monkeypatch) -> None:
    from hangar.mcp import server

    monkeypatch.setattr(server, "MAX_RESULT_BYTES", 512)
    token, _ = issue(app, ["gh-main"])
    e = err(call(app, token, "hangar_list_findings", _list_findings_args()))
    assert e["code"] == "response_too_large"


def test_per_token_rate_limit_is_shared_with_the_rest_surface(monkeypatch) -> None:
    from hangar.auth import agent_tokens, forward_auth

    monkeypatch.setattr(agent_tokens, "limiter", RateLimiter(limit=3, window=60))
    monkeypatch.setattr(forward_auth, "limiter", agent_tokens.limiter)
    with agent_app(monkeypatch) as c:
        token, _ = issue(c, ["gh-main"])
        other, _ = issue(c, ["gh-main"])
        assert c.get("/api/v1/agent/whoami", headers=bearer(token)).status_code == 200
        codes = [rpc(c, "tools/list", token=token).status_code for _ in range(3)]
        assert codes == [200, 200, 429]
        r = rpc(c, "tools/list", token=token)
        assert r.json()["detail"]["code"] == "rate_limited"
        assert int(r.headers["Retry-After"]) >= 1
        assert c.get("/api/v1/agent/whoami", headers=bearer(token)).status_code == 429
        # Another token has its own budget.
        assert rpc(c, "tools/list", token=other).status_code == 200


def test_the_spa_catch_all_never_swallows_mcp(monkeypatch, tmp_path) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html>spa</html>")
    with agent_app(monkeypatch, HANGAR_STATIC_DIR=str(static)) as c:
        token, _ = issue(c, ["gh-main"])
        assert c.get("/some/client/route").text == "<html>spa</html>"
        r = rpc(c, "tools/list")
        assert r.status_code == 401 and "spa" not in r.text
        assert tools_list(c, token) == ALL_TOOLS[:3]
        r = c.get(MCP, headers=bearer(token))
        assert r.status_code == 405 and "spa" not in r.text


def test_posture_names_mcp_for_the_proxy(monkeypatch) -> None:
    with agent_app(monkeypatch, **_FA) as c:
        warnings = c.get("/api/v1/access", headers={**_PROXY, "Remote-User": "paul"}).json()
        text = next(w["message"] for w in warnings["warnings"] if w["code"] == "agent-access")
        assert "/mcp" in text and "/api/v1/agent/" in text and "without SSO" in text


# ========================================== the official SDK client, real HTTP
class _Recorder:
    def __init__(self, secrets: list[str]) -> None:
        self.secrets = secrets
        self.steps: list[str] = []

    def _clean(self, text: str) -> str:
        for s in self.secrets:
            text = text.replace(s, "<redacted>")
        text = re.sub(r"\d{4}-\d{2}-\d{2}T[0-9:.]+(\+00:00|Z)?", "<timestamp>", text)
        text = re.sub(r"\b(ev|pv)_[0-9a-f]{16,24}\b", r"\1_<id>", text)
        text = re.sub(r"\bvf_[0-9a-f]{16}\b", "vf_<id>", text)
        return re.sub(r"\bat_[0-9a-f]{12}\b", "at_<id>", text)

    def add(self, title: str, request: Any, result: Any) -> None:
        body = json.dumps(result, indent=2, sort_keys=False)
        if len(body) > 4000:
            body = body[:4000] + "\n… (truncated for the transcript)"
        self.steps.append(
            f"### {title}\n\n```json\n{self._clean(json.dumps(request, indent=2))}\n```\n\n"
            f"```json\n{self._clean(body)}\n```\n"
        )


def _structured(result: Any) -> dict[str, Any]:
    assert result.structuredContent is not None
    return result.structuredContent


@pytest.fixture
def live(monkeypatch):
    with agent_app(monkeypatch) as c, LiveHangar() as server:
        yield c, server


def test_the_official_sdk_client_diagnoses_and_verifies_over_http(live) -> None:
    api, server = live
    token, info = issue(api, ["gh-main"], scopes=["findings:read", "verify"])
    rec = _Recorder([token, server.url])
    endpoint = server.url + MCP

    async def session() -> None:
        async with (
            httpx.AsyncClient(headers=bearer(token), timeout=30) as http,
            streamable_http_client(endpoint, http_client=http) as (read, write, _),
            ClientSession(read, write, read_timeout_seconds=timedelta(seconds=60)) as client,
        ):
            init = await client.initialize()
            assert "verified_pass" in (init.instructions or "")
            tools = (await client.list_tools()).tools
            assert [t.name for t in tools] == ALL_TOOLS
            rec.add(
                "tools/list",
                {"method": "tools/list"},
                [{"name": t.name, "readOnlyHint": t.annotations.readOnlyHint} for t in tools],
            )

            args: dict[str, Any] = {"remote_url": "git@github.com:get2knowio/get2know-web.git"}
            res = await client.call_tool("hangar_resolve_repo", args)
            assert not res.isError, res
            repo = _structured(res)
            assert (repo["connection_id"], repo["repo_id"]) == ("gh-main", "get2know-web")
            rec.add("hangar_resolve_repo", args, repo)

            args = {"connection_id": "gh-main", "repo_id": "get2know-web"}
            page = _structured(await client.call_tool("hangar_list_findings", args))
            fails = [f["check_id"] for f in page["findings"]]
            assert "security_md" in fails and page["simulated"] is True
            assert page["compliance_established"] is False
            rec.add("hangar_list_findings", args, page)

            # SC-003 over HTTP: same answer as the UI's repo detail.
            ui = api.get("/api/v1/repos/gh-main/get2know-web").json()
            ui_fails = sorted(
                c["id"]
                for g in ui["check_groups"]
                for c in g["checks"]
                if c["determination"] == "fail"
            )
            assert sorted(fails) == ui_fails

            args = {
                "connection_id": "gh-main",
                "repo_id": "get2know-web",
                "check_id": "security_md",
                "evaluation_id": page["evaluation_id"],
            }
            plan = _structured(await client.call_tool("hangar_get_fix_plan", args))
            assert plan["kind"] == "config_pr" and plan["handoff"]["to_operator"] is False
            assert plan["plan_id"] is None and plan["diff_preview"] is None
            rec.add("hangar_get_fix_plan", args, plan)

            args = {
                "connection_id": "gh-main",
                "repo_id": "get2know-web",
                "check_ids": ["security_md"],
            }
            started = _structured(await client.call_tool("hangar_verify_fix", args))
            vid = started["verification_id"]
            rec.add("hangar_verify_fix (start)", args, started)
            poll = {**args, "verification_id": vid}
            v = started
            for _ in range(100):
                if v["status"] != "pending":
                    break
                await anyio.sleep(0.1)
                v = _structured(await client.call_tool("hangar_verify_fix", poll))
            # The demo read changes nothing upstream: honestly not verified, and simulated.
            assert (v["status"], v["outcome"], v["simulated"]) == (
                "completed",
                "not_verified",
                True,
            )
            assert v["checks"][0]["verdict"] == "still_failing"
            rec.add("hangar_verify_fix (poll)", poll, v)

            res = await client.call_tool("hangar_verify_fix", args)
            assert res.isError and _structured(res)["code"] == "rate_limited"
            rec.add("hangar_verify_fix (cooldown)", args, _structured(res))

            # The write tool (spec 012) is not listed for this token (no fix:pr scope); bad
            # arguments are refused as such, and an unknown tool is refused.
            listed = [t.name for t in (await client.list_tools()).tools]
            assert "hangar_open_fix_pr" not in listed
            res = await client.call_tool("hangar_open_fix_pr", {})
            assert res.isError and _structured(res)["code"] == "invalid_arguments"
            res = await client.call_tool("hangar_delete_repo", {})
            assert res.isError and _structured(res)["code"] == "unknown_tool"

    anyio.run(session)

    # The operator revokes the token: the next request is refused at the door (HTTP 401).
    assert api.delete(f"/api/v1/access/agent-tokens/{info['id']}").status_code == 200
    r = httpx.post(
        endpoint,
        json={"jsonrpc": "2.0", "id": 9, "method": "tools/list"},
        headers={**ACCEPT, **bearer(token)},
    )
    assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_token"
    rec.add(
        "tools/list (after revocation)",
        {"method": "tools/list"},
        {"http_status": r.status_code, **r.json()},
    )

    text = "\n".join(rec.steps)
    assert token not in text
    if os.environ.get("HANGAR_WRITE_TRANSCRIPT") == "1":
        TRANSCRIPT.write_text(
            "# Sanitized MCP transcript over HTTP (spec 016)\n\n"
            "Generated by `backend/tests/integration/test_mcp_http.py` with "
            "`HANGAR_WRITE_TRANSCRIPT=1`: the MCP SDK's own `streamable_http_client` + "
            "`ClientSession`, sending `Authorization: Bearer <token>`, against `POST /mcp` on a "
            "live Hangar (uvicorn, loopback) serving **demo/fixture data** (`simulated: true`). "
            "No provider account and no real coding agent were involved; this is not the "
            "real-deployment acceptance run. Tokens, URLs, timestamps and ids are redacted.\n\n"
            + text
        )


def test_hangar_fix_stops_with_invalid_token_after_revocation(live) -> None:
    from hangar.agent_workflow.hangar import HangarError, Tools

    api, server = live
    token, info = issue(api, ["gh-main"], scopes=["findings:read", "verify"])
    env = {"HANGAR_MCP_URL": server.url, "HANGAR_MCP_TOKEN": token}

    async def names() -> set[str]:
        tools = Tools.from_env(env)
        try:
            return await tools.whoami_tools()
        finally:
            await tools.aclose()

    assert anyio.run(names) == set(ALL_TOOLS)
    api.delete(f"/api/v1/access/agent-tokens/{info['id']}")
    with pytest.raises(HangarError) as exc:
        anyio.run(names)
    assert exc.value.code == "invalid_token" and token not in str(exc.value)

    async def read() -> dict:
        tools = Tools.from_env(env)
        try:
            return await tools.tool("hangar_list_findings", **_list_findings_args())
        finally:
            await tools.aclose()

    with pytest.raises(HangarError) as exc:
        anyio.run(read)
    assert exc.value.code == "invalid_token"
