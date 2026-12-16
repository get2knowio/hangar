# Implementation Plan: Hangar MCP over in-app streamable HTTP at `/mcp`

**Branch**: `016-mcp-http` | **Date**: 2026-12-16 | **Spec**: [spec.md](spec.md)

## Summary

Serve the four spec-008 MCP tools from the Hangar app at `POST /mcp` (MCP streamable HTTP, stateless,
JSON responses) instead of a local stdio adapter. The endpoint sits behind the SAME agent branch of
`ForwardAuthMiddleware` that guards `/api/v1/agent/` (agent-access gate, trusted proxy, bearer token,
per-token rate limit), so there is one door with one lock. Tool handlers call the agent services
directly with the authenticated principal. `hangar-fix` becomes an MCP-over-HTTP client of `/mcp`.
The stdio adapter and `hangar-mcp` are removed; the SDK becomes a server dependency.

## Technical Context

**Language/Version**: Python 3.12+ (CI/image 3.14); TypeScript (copy-only touch in `AgentAccess.tsx`)
**Primary Dependencies**: FastAPI/Starlette, `mcp~=1.30.0` (official SDK: `mcp.server.lowlevel.Server`,
`StreamableHTTPSessionManager(stateless=True, json_response=True, max_request_body_size=64 KiB)`), httpx
**Storage**: unchanged (no migration; Alembic head stays `b1c2d3e4f5a6`)
**Testing**: pytest (TestClient for raw JSON-RPC; uvicorn on an ephemeral loopback port for the SDK's
`streamable_http_client` + `ClientSession` and for the `hangar-fix` e2e suite)
**Target Platform**: the Hangar container image (linux/amd64, linux/arm64)
**Constraints**: no second door (Constitution III); honest state (VIII); no new env knob
**Scale/Scope**: 4 tools; ~6 source files changed, 1 added; docs; tests

## Grounding (verified against `main` @ 1e1858d)

| Anchor | Finding |
|---|---|
| `backend/src/hangar/auth/forward_auth.py:79-89,130-205` | Agent branch: `path.startswith(AGENT_PREFIX)` → `_dispatch_agent` (agent_access gate, forward-auth trusted peer + identity mismatch, `authenticate`, `limiter.check`, `request.state.agent`). `/mcp` joins this branch by exact match. |
| `backend/src/hangar/auth/agent_tokens.py:47,197-247` | `AGENT_PREFIX`, `authenticate()` (revoked/expired/mode/issuer, `last_used_at`), `limiter` 120/60 s. Reused unchanged. |
| `backend/src/hangar/api/agent.py:36-177` | REST handlers: scope via `_require`, services `agent_findings.resolve_remote/list_findings/fix_plan`, `verification.request_verification/to_contract/get_verification`, background `run_verification`. MCP handlers call the same functions. |
| `backend/src/hangar/mcp/tools.py` | `TOOLS` registry with REST-client handlers → handlers become server-side `(ToolContext, args)`. Schemas/annotations/summaries unchanged. |
| `backend/src/hangar/mcp/server.py` | stdio wiring; `INSTRUCTIONS`, `tool_definition`, `error_result`, `call` kept and moved server-side; `_serve`/`run`/`stdio_server` removed. |
| `backend/src/hangar/mcp/client.py`, `__main__.py` | stdio adapter's REST client + entry → replaced by `client.py` = `hangar-fix`'s MCP-over-HTTP client; `__main__.py` removed. |
| `backend/src/hangar/agent_workflow/hangar.py:14-15,67-71` | `hangar-fix` calls `hangar.mcp.server.call(client, …)` — the stdio dispatcher over REST. Becomes `client.call_tool` over `/mcp`. |
| `backend/src/hangar/main.py:172-260,263-293` | Routers then `_mount_spa` (greedy GET catch-all). `/mcp` route is added before `_mount_spa`; the session manager runs inside `lifespan`. |
| `backend/pyproject.toml` | `mcp` is an extra; `hangar-mcp` script. → dependency; script removed. |
| `deploy/Dockerfile` | `uv export --locked --no-dev --extra postgres`: a base dependency is exported automatically; no Dockerfile change. |
| `scripts/release/smoke_image.sh`, `.github/workflows/image.yml` | Packaged smoke; a new `scripts/release/smoke_mcp.sh` runs after it on the same built image. |

## Constitution Check

| Principle | Gate | Status |
|---|---|---|
| I Provider-agnostic | No platform string added; tools call provider-neutral services | PASS |
| II PR-first | No write tool, no remediation path touched | PASS |
| III Fail closed (NON-NEGOTIABLE) | `/mcp` enters the existing agent branch before routing; exact-path exemption; no cookie/header authority; refusals before tool code; no new env knob; Origin refused | PASS |
| IV Checks are data | untouched | PASS |
| V Homelab simplicity | one fewer process on the agent's machine; one dependency moves from extra to base (already locked) | PASS |
| VI Resilience / rate limits | per-token budget shared with REST; verification bounded as before | PASS |
| VII Typed contracts | tool output schemas still derive from `agent_contract`; OpenAPI unchanged (no REST change) | PASS |
| VIII Honest state (NON-NEGOTIABLE) | results are the service results; errors structured; ledger records owner gaps | PASS |

## Design

1. **Middleware**: `MCP_PATH = "/mcp"` in `auth/agent_tokens.py`; `is_agent_path(path)` =
   `path == MCP_PATH or path.startswith(AGENT_PREFIX)`; the middleware dispatches on it. The untrusted-
   peer action text names "the Hangar URL" instead of `HANGAR_MCP_URL`.
2. **`hangar/mcp/server.py`** (server-side): `build_server()` returns a lowlevel `Server` whose
   `list_tools` filters `TOOLS` by the principal on `server.request_context.request.state.agent`, and
   whose `call_tool` runs `call(principal, name, arguments)`: unknown tool → `unknown_tool`; input model
   validation → `invalid_arguments`; scope → `missing_scope`; open a DB session; run the handler; an
   `HTTPException` with an agent-error detail → `isError` result with that detail; any other exception
   → logged by type, `unexpected_response` error without the exception text; serialize; > 256 KiB →
   `response_too_large`; else `CallToolResult(structuredContent=…, content=[summary])`. A missing
   principal (unreachable behind the middleware) → `invalid_token`.
3. **`hangar/mcp/http.py`**: `McpEndpoint` ASGI app: non-POST → 405 `Allow: POST`; `Origin` present →
   403 agent error; else `session_manager.handle_request`. `create_session_manager()` builds the SDK
   manager (stateless, JSON, 64 KiB). `main.create_app` stores the manager on `app.state`, appends
   `Route("/mcp", McpEndpoint(...), methods=["GET","POST","DELETE"])` before `_mount_spa`, and
   `lifespan` enters `manager.run()`.
4. **`hangar/mcp/tools.py`**: `ToolContext(session, principal)`; handlers call services exactly as
   `api/agent.py` does, building `ResolveBody`/`VerifyBody` for identical validation; verify schedules
   `verification.start_background(row.id)` (a strong-referenced asyncio task running
   `run_verification`).
5. **`hangar/mcp/client.py`** (agent side, for `hangar-fix`): `load_config` unchanged in rules;
   `endpoint` = base URL + `/mcp` (or the URL itself when it already ends in `/mcp`). `HangarMcpClient`:
   httpx, 30 s, no redirects, 256 KiB cap, bearer header only; `initialize()` once, then
   `list_tools()`/`call_tool()`; HTTP refusals → `ToolError(detail)`; JSON-RPC error → `ToolError`
   (`unexpected_response`); returns `(is_error, structured)`.
6. **`agent_workflow/hangar.py`**: `Tools` wraps `HangarMcpClient`; `whoami_tools()` = names from
   `tools/list`; `tool()` = `call_tool`.
7. **Removals**: `mcp/__main__.py`, stdio code, `hangar-mcp` script, `[mcp]` extra (dep moved).
8. **Docs/ledger/posture/deploy**: as FR-012/013/016; `.env.example` comment only.
9. **Packaged evidence**: `scripts/release/smoke_mcp.sh` (agent access on, demo seed on, disabled mode,
   loopback publish): no token → 401; issue token via API; `initialize`, `tools/list`,
   `tools/call hangar_list_findings`; GET → 405. Added as a step in `image.yml`'s smoke job.

## Project Structure

```text
specs/016-mcp-http/        spec, plan, research, data-model, contracts/mcp-http.md, quickstart, tasks
backend/src/hangar/
  auth/agent_tokens.py     MCP_PATH, is_agent_path
  auth/forward_auth.py     dispatch on is_agent_path
  auth/posture.py          warning text names /mcp
  config.py                agent_access description names /mcp
  mcp/__init__.py          package doc
  mcp/http.py              NEW: endpoint + session manager
  mcp/server.py            server-side MCP server
  mcp/tools.py             server-side handlers
  mcp/client.py            hangar-fix's HTTP MCP client
  mcp/__main__.py          REMOVED
  services/verification.py start_background
  agent_workflow/hangar.py, cli.py, __init__.py, instructions.md
  main.py                  route + lifespan
backend/pyproject.toml, backend/uv.lock
backend/tests/integration/test_mcp_http.py        NEW (boundary, modes, bounds, agreement, SDK client)
backend/tests/integration/test_mcp_stdio.py       RETIRED (ported to test_mcp_http.py)
backend/tests/unit/test_mcp_schemas.py            ported to the new client/server
backend/tests/e2e_agent_workflow/fixture.py       _LiveHangar moved to agent_support
scripts/release/smoke_mcp.sh, .github/workflows/image.yml
docs/agent-mcp.md, docs/agent-workflow.md, docs/release/ledger.toml (+ LEDGER.md), CHANGELOG.md
deploy/.env.example (comment), CONTRIBUTING.md (one table row), frontend/src/components/AgentAccess.tsx (copy)
```

## Complexity Tracking

None. No principle is violated.
