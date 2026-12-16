"""The MCP tool surface (spec 008) and ``hangar-fix``'s bounded ``/mcp`` client (spec 016)."""

from __future__ import annotations

import asyncio
import json

import httpx
import jsonschema
import pytest

from hangar.agent_contract import TOOL_SCOPES, AgentScope
from hangar.auth.agent_tokens import AgentPrincipal
from hangar.mcp import server as mcp_server
from hangar.mcp.client import (
    MAX_RESPONSE_BYTES,
    ClientConfig,
    ConfigError,
    HangarMcpClient,
    ToolError,
    load_config,
)
from hangar.mcp.tools import TOOLS, TOOLS_BY_NAME

TOKEN = "hgr_at_0123456789ab_" + "A" * 43


def test_exactly_the_four_read_tools_and_the_one_fix_pr_tool_are_offered() -> None:
    assert [t.name for t in TOOLS] == [
        "hangar_resolve_repo",
        "hangar_list_findings",
        "hangar_get_fix_plan",
        "hangar_verify_fix",
        "hangar_open_fix_pr",
    ]
    assert set(TOOL_SCOPES) == set(TOOLS_BY_NAME)
    # Spec 012: the only write tool needs its own opt-in scope, never a read scope.
    writes = [t.name for t in TOOLS if t.scope is AgentScope.fix_pr]
    assert writes == ["hangar_open_fix_pr"]


@pytest.mark.parametrize("spec", TOOLS, ids=lambda t: t.name)
def test_tool_definitions_are_valid_json_schema_and_small(spec) -> None:
    tool = mcp_server.tool_definition(spec)
    for schema in (tool.inputSchema, tool.outputSchema):
        assert schema["type"] == "object"
        jsonschema.Draft202012Validator.check_schema(schema)
    assert tool.inputSchema.get("additionalProperties") is False
    assert len(json.dumps(tool.model_dump(mode="json", by_alias=True))) < 16_000
    ann = tool.annotations
    assert ann is not None and ann.destructiveHint is False
    if spec.name == "hangar_verify_fix":
        # It asks Hangar to read the provider: not read-only, but never destructive.
        assert (ann.readOnlyHint, ann.openWorldHint) == (False, True)
        assert spec.scope is AgentScope.verify
    elif spec.name == "hangar_open_fix_pr":
        # Spec 012 / #220: it opens a review PR — a write, never destructive, idempotent.
        assert (ann.readOnlyHint, ann.destructiveHint) == (False, False)
        assert (ann.idempotentHint, ann.openWorldHint) == (True, True)
        assert spec.scope is AgentScope.fix_pr
    else:
        assert (ann.readOnlyHint, ann.openWorldHint) == (True, False)
        assert spec.scope is AgentScope.findings_read
    assert "untrusted" in spec.description or spec.name in {
        "hangar_resolve_repo",
        "hangar_verify_fix",
        "hangar_open_fix_pr",
    }


def test_instructions_state_the_honesty_rules() -> None:
    text = mcp_server.INSTRUCTIONS
    for phrase in ("verified_pass", "Never suppress", "untrusted_*", "pull request"):
        assert phrase in text


# ------------------------------------------------------------------------- config
@pytest.mark.parametrize(
    ("env", "fragment"),
    [
        ({}, "HANGAR_MCP_URL is not set"),
        ({"HANGAR_MCP_URL": "http://hangar.lan"}, "clear text"),
        ({"HANGAR_MCP_URL": "ftp://hangar.lan"}, "https://"),
        ({"HANGAR_MCP_URL": "https://u:p@hangar.lan"}, "credentials"),
        ({"HANGAR_MCP_URL": "https://hangar.lan"}, "HANGAR_MCP_TOKEN"),
        ({"HANGAR_MCP_URL": "https://hangar.lan", "HANGAR_MCP_TOKEN": "ghp_nope"}, "format"),
        (
            {"HANGAR_MCP_URL": "https://hangar.lan", "HANGAR_MCP_TOKEN_FILE": "/nonexistent/x"},
            "could not be read",
        ),
        (
            {
                "HANGAR_MCP_URL": "https://hangar.lan",
                "HANGAR_MCP_TOKEN": TOKEN,
                "HANGAR_MCP_CA_BUNDLE": "/nonexistent/ca.pem",
            },
            "CA_BUNDLE",
        ),
    ],
)
def test_bad_configuration_refuses_to_start_without_echoing_the_token(env, fragment) -> None:
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    assert fragment in str(exc.value)
    assert "ghp_nope" not in str(exc.value)


def test_loopback_http_and_token_file_are_accepted(tmp_path) -> None:
    f = tmp_path / "token"
    f.write_text(TOKEN + "\n")
    cfg = load_config({"HANGAR_MCP_URL": "http://127.0.0.1:8108/", "HANGAR_MCP_TOKEN_FILE": str(f)})
    assert (cfg.url, cfg.token) == ("http://127.0.0.1:8108", TOKEN)
    assert cfg.endpoint == "http://127.0.0.1:8108/mcp"
    assert TOKEN not in repr(cfg)


@pytest.mark.parametrize(
    "url",
    [
        "https://hangar.lan",
        "https://hangar.lan/",
        "https://hangar.lan/mcp",
        "https://hangar.lan/mcp/",
    ],
)
def test_the_hangar_url_or_the_mcp_endpoint_url_is_accepted(url) -> None:
    cfg = load_config({"HANGAR_MCP_URL": url, "HANGAR_MCP_TOKEN": TOKEN})
    assert cfg.endpoint == "https://hangar.lan/mcp"


def test_a_query_string_is_refused_so_a_token_cannot_ride_in_the_url() -> None:
    with pytest.raises(ConfigError):
        load_config(
            {"HANGAR_MCP_URL": f"https://hangar.lan/mcp?token={TOKEN}", "HANGAR_MCP_TOKEN": TOKEN}
        )


# ------------------------------------------------------------------ bounded calls
def _client(handler) -> HangarMcpClient:
    return HangarMcpClient(
        ClientConfig(url="https://hangar.test", token=TOKEN),
        transport=httpx.MockTransport(handler),
    )


def _mcp_server(tool_result: dict | None = None):
    """A MockTransport handler that speaks just enough stateless MCP."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        msg = json.loads(request.content)
        if "id" not in msg:
            return httpx.Response(202)
        result: dict = {}
        if msg["method"] == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {}}
        elif msg["method"] == "tools/list":
            result = {"tools": [{"name": "hangar_resolve_repo", "inputSchema": {}}]}
        elif msg["method"] == "tools/call":
            result = tool_result or {"isError": False, "structuredContent": {"ok": True}}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": result})

    return handler, seen


def _run(coro_fn, handler):
    async def go():
        client = _client(handler)
        try:
            return await coro_fn(client)
        finally:
            await client.aclose()

    return asyncio.run(go())


def test_the_client_initializes_once_then_calls_over_one_endpoint() -> None:
    handler, seen = _mcp_server()
    out = _run(lambda c: c.call_tool("hangar_resolve_repo", {"remote_url": "x"}), handler)
    assert out == (False, {"ok": True})
    methods = [json.loads(r.content).get("method") for r in seen]
    assert methods == ["initialize", "notifications/initialized", "tools/call"]
    for r in seen:
        assert r.url == httpx.URL("https://hangar.test/mcp")
        assert r.headers["Authorization"] == f"Bearer {TOKEN}"
        assert TOKEN not in str(r.url) and TOKEN not in r.content.decode()
    assert seen[-1].headers["MCP-Protocol-Version"] == "2025-06-18"
    assert "Origin" not in seen[-1].headers


def test_redirects_are_not_followed() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(307, headers={"Location": "https://evil.example/steal"})

    with pytest.raises(ToolError) as exc:
        _run(lambda c: c.list_tools(), handler)
    assert len(seen) == 1 and exc.value.error["code"] == "unexpected_response"


def test_oversized_responses_are_refused() -> None:
    big = b'{"x":"' + b"a" * (MAX_RESPONSE_BYTES + 10) + b'"}'
    with pytest.raises(ToolError) as exc:
        _run(lambda c: c.initialize(), lambda r: httpx.Response(200, content=big))
    assert exc.value.error["code"] == "response_too_large"


def test_unreachable_hangar_is_reported_not_retried() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ConnectError("refused")

    with pytest.raises(ToolError) as exc:
        _run(lambda c: c.list_tools(), handler)
    assert exc.value.error["code"] == "hangar_unreachable" and len(calls) == 1


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "invalid_token"),
        (403, "agent_access_disabled"),
        (403, "untrusted_peer"),
        (429, "rate_limited"),
    ],
)
def test_http_refusals_keep_hangars_structured_code(status, code) -> None:
    err = {"code": code, "message": "m", "action": "a"}
    with pytest.raises(ToolError) as exc:
        _run(lambda c: c.list_tools(), lambda r: httpx.Response(status, json={"detail": err}))
    assert exc.value.error == err and exc.value.status == status


def test_tool_errors_pass_through_and_contract_drift_is_caught() -> None:
    err = {"code": "missing_scope", "message": "m", "action": "a"}
    handler, _ = _mcp_server({"isError": True, "structuredContent": err})
    assert _run(lambda c: c.call_tool("hangar_verify_fix", {}), handler) == (True, err)
    handler, _ = _mcp_server({"content": []})
    with pytest.raises(ToolError) as exc:
        _run(lambda c: c.call_tool("hangar_verify_fix", {}), handler)
    assert exc.value.error["code"] == "unexpected_response"

    def jsonrpc_error(request: httpx.Request) -> httpx.Response:
        msg = json.loads(request.content)
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -1, "message": "no"}},
        )

    with pytest.raises(ToolError) as exc:
        _run(lambda c: c.list_tools(), jsonrpc_error)
    assert exc.value.error["code"] == "unexpected_response"
    # Anything that is not Hangar (e.g. an SSO login page) is reported, not parsed.
    with pytest.raises(ToolError) as exc:
        _run(lambda c: c.list_tools(), lambda r: httpx.Response(200, text="<html>login</html>"))
    assert exc.value.error["code"] == "unexpected_response"


# ------------------------------------------------------------ server-side guards
def _principal(*scopes: AgentScope) -> AgentPrincipal:
    from datetime import UTC, datetime

    return AgentPrincipal(
        token_id="at_000000000000",
        token_name="t",
        scopes=frozenset(scopes),
        connection_ids=("c",),
        repos=None,
        expires_at=datetime.now(UTC),
        issued_by="op",
    )


def test_tools_are_listed_by_the_tokens_scopes_and_hidden_without_one() -> None:
    read = ["hangar_resolve_repo", "hangar_list_findings", "hangar_get_fix_plan"]
    assert [t.name for t in mcp_server.allowed_tools(_principal(AgentScope.findings_read))] == read
    assert [t.name for t in mcp_server.allowed_tools(_principal(AgentScope.verify))] == [
        "hangar_verify_fix"
    ]
    assert mcp_server.allowed_tools(None) == []


def test_the_fix_pr_tool_is_listed_only_for_a_fix_pr_token_while_the_server_allows_it(
    monkeypatch,
) -> None:
    from hangar.config import get_settings

    monkeypatch.setattr(get_settings(), "agent_fix_pr", True)
    names = [t.name for t in mcp_server.allowed_tools(_principal(AgentScope.fix_pr))]
    assert names == ["hangar_open_fix_pr"]
    read = [t.name for t in mcp_server.allowed_tools(_principal(AgentScope.findings_read))]
    assert "hangar_open_fix_pr" not in read
    monkeypatch.setattr(get_settings(), "agent_fix_pr", False)
    assert mcp_server.allowed_tools(_principal(AgentScope.fix_pr)) == []


def test_dispatch_fails_closed_and_validates_before_any_service_runs(monkeypatch) -> None:
    from hangar.persistence import db

    def no_db():  # pragma: no cover - must not run
        raise AssertionError("no service call expected")

    monkeypatch.setattr(db, "get_sessionmaker", no_db)

    def run(principal, name, args):
        r = asyncio.run(mcp_server.call(principal, name, args))
        assert r.isError
        return r.structuredContent["code"]

    p = _principal(AgentScope.findings_read)
    assert run(None, "hangar_list_findings", {}) == "invalid_token"
    assert run(p, "hangar_delete_repo", {}) == "unknown_tool"
    assert run(p, "hangar_open_fix_pr", {}) == "invalid_arguments"
    fix_args = {"connection_id": "c", "repo_id": "r", "check_id": "x", "plan_id": "fp1.x.y"}
    # A read token never reaches the write path: refused for the scope before anything runs.
    assert run(p, "hangar_open_fix_pr", fix_args) == "missing_scope"
    # A fix:pr token is still refused while HANGAR_AGENT_FIX_PR is off (checked every call).
    from hangar.config import get_settings

    monkeypatch.setattr(get_settings(), "agent_fix_pr", False)
    assert run(_principal(AgentScope.fix_pr), "hangar_open_fix_pr", fix_args) == (
        "agent_writes_disabled"
    )
    assert run(
        p, "hangar_list_findings", {"connection_id": "c", "repo_id": "r", "limit": 1000}
    ) == ("invalid_arguments")
    assert run(p, "hangar_list_findings", {"connection_id": "c", "repo_id": "r", "extra": 1}) == (
        "invalid_arguments"
    )
    assert run(
        p, "hangar_verify_fix", {"connection_id": "c", "repo_id": "r", "check_ids": ["x"]}
    ) == ("missing_scope")


def test_the_mcp_sdk_does_not_change_the_servers_http_stack() -> None:
    """Regression: mcp 2.x pulls in ``httpx2``, and authlib's OIDC client switches to it
    whenever it is importable. Installing the MCP SDK then changed the server's OIDC transport
    and bypassed the suite's respx mocks. Since spec 016 the SDK is a server dependency, so the
    pin to the 1.x SDK (which uses ``httpx`` like the rest of Hangar) now guards the image too.
    """
    import importlib.util

    import httpx
    from authlib.integrations.httpx_client import _compat

    assert importlib.util.find_spec("httpx2") is None
    assert _compat.httpx2 is httpx
