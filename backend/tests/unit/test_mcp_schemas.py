"""The MCP tool surface and the adapter's local guards (spec 008 FR-015..FR-021)."""

from __future__ import annotations

import asyncio
import json

import httpx
import jsonschema
import pytest

from hangar.agent_contract import TOOL_SCOPES, AgentScope
from hangar.mcp import server as mcp_server
from hangar.mcp.client import (
    MAX_RESPONSE_BYTES,
    AdapterConfig,
    ConfigError,
    HangarAgentClient,
    ToolError,
    load_config,
    segment,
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


# ------------------------------------------------------------------ path segments
@pytest.mark.parametrize(
    "bad",
    ["..", ".", "a/b", "../../access/agent-tokens", "a b", "", "x" * 129, "a%2fb", "a?b", "a#b"],
)
def test_identifiers_cannot_escape_the_agent_prefix(bad) -> None:
    with pytest.raises(ToolError) as exc:
        segment(bad, "repo_id")
    assert exc.value.error["code"] == "invalid_arguments"


def test_valid_identifiers_pass_through() -> None:
    assert segment("get2know-web", "repo_id") == "get2know-web"
    assert segment("my.repo_1", "repo_id") == "my.repo_1"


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
    assert TOKEN not in repr(cfg)


# ------------------------------------------------------------------ bounded calls
def _client(handler) -> HangarAgentClient:
    return HangarAgentClient(
        AdapterConfig(url="https://hangar.test", token=TOKEN),
        transport=httpx.MockTransport(handler),
    )


def _call(name: str, args: dict, handler) -> dict:
    async def go() -> dict:
        client = _client(handler)
        try:
            result = await mcp_server.call(client, name, args)
        finally:
            await client.aclose()
        return {
            "is_error": result.isError,
            "data": result.structuredContent,
            "text": result.content[0].text,
        }

    return asyncio.run(go())


def test_the_token_is_sent_only_as_a_bearer_header_and_redirects_are_not_followed() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"Location": "https://evil.example/steal"})

    out = _call("hangar_resolve_repo", {"remote_url": "git@github.com:a/b.git"}, handler)
    assert len(seen) == 1
    assert seen[0].headers["Authorization"] == f"Bearer {TOKEN}"
    assert seen[0].url.path == "/api/v1/agent/resolve"
    assert TOKEN not in seen[0].url.query.decode()
    assert out["is_error"] and out["data"]["code"] == "unexpected_response"


def test_oversized_responses_are_refused() -> None:
    big = b'{"x":"' + b"a" * (MAX_RESPONSE_BYTES + 10) + b'"}'
    out = _call(
        "hangar_resolve_repo",
        {"remote_url": "git@github.com:a/b.git"},
        lambda r: httpx.Response(200, content=big),
    )
    assert out["data"]["code"] == "response_too_large"


def test_unreachable_hangar_is_reported_not_retried() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ConnectError("refused")

    out = _call("hangar_resolve_repo", {"remote_url": "git@github.com:a/b.git"}, handler)
    assert out["data"]["code"] == "hangar_unreachable" and len(calls) == 1


def test_hangar_errors_pass_through_and_contract_drift_is_caught() -> None:
    err = {"code": "missing_scope", "message": "m", "action": "a"}
    out = _call(
        "hangar_verify_fix",
        {"connection_id": "c", "repo_id": "r", "check_ids": ["x"]},
        lambda r: httpx.Response(403, json={"detail": err}),
    )
    assert out["is_error"] and out["data"] == err and out["text"].startswith("missing_scope")
    out = _call(
        "hangar_resolve_repo",
        {"remote_url": "git@github.com:a/b.git"},
        lambda r: httpx.Response(200, json={"unexpected": True}),
    )
    assert out["data"]["code"] == "unexpected_response"


def test_arguments_are_validated_before_any_call() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("no request expected")

    out = _call(
        "hangar_list_findings", {"connection_id": "c", "repo_id": "r", "limit": 1000}, handler
    )
    assert out["data"]["code"] == "invalid_arguments"
    out = _call("hangar_list_findings", {"connection_id": "c", "repo_id": "r", "extra": 1}, handler)
    assert out["data"]["code"] == "invalid_arguments"
    out = _call(
        "hangar_get_fix_plan",
        {"connection_id": "c", "repo_id": "../access", "check_id": "x", "evaluation_id": "ev_1"},
        handler,
    )
    assert out["data"]["code"] == "invalid_arguments"
    out = _call("hangar_open_fix_pr", {}, handler)
    assert out["data"]["code"] == "invalid_arguments"
    out = _call(
        "hangar_open_fix_pr",
        {"connection_id": "c", "repo_id": "r", "check_id": "../../access", "plan_id": "fp1.x.y"},
        handler,
    )
    assert out["data"]["code"] == "invalid_arguments"
    out = _call("hangar_delete_repo", {}, handler)
    assert out["data"]["code"] == "unknown_tool"


def test_tools_are_listed_by_the_tokens_scopes_and_hidden_when_rejected() -> None:
    def who(tools):
        return lambda r: httpx.Response(200, json={"tools": tools})

    async def names(handler) -> list[str]:
        client = _client(handler)
        try:
            return [t.name for t in await mcp_server.allowed_tools(client)]
        finally:
            await client.aclose()

    read = ["hangar_resolve_repo", "hangar_list_findings", "hangar_get_fix_plan"]
    assert asyncio.run(names(who(read))) == read
    assert (
        asyncio.run(
            names(
                lambda r: httpx.Response(
                    401, json={"detail": {"code": "invalid_token", "message": "m", "action": "a"}}
                )
            )
        )
        == []
    )


def test_the_mcp_extra_does_not_change_the_servers_http_stack() -> None:
    """Regression: mcp 2.x pulls in ``httpx2``, and authlib's OIDC client switches to it
    whenever it is importable. Installing ``hangar[mcp]`` (as CI does with --all-extras) then
    changed the server's OIDC transport and bypassed the suite's respx mocks. The extra is
    pinned to the 1.x SDK, which uses ``httpx`` like the rest of Hangar.
    """
    import importlib.util

    import httpx
    from authlib.integrations.httpx_client import _compat

    assert importlib.util.find_spec("httpx2") is None
    assert _compat.httpx2 is httpx
