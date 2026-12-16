# Tasks: Hangar MCP over in-app streamable HTTP at `/mcp`

**Input**: `specs/016-mcp-http/` (spec, plan, research, data-model, contracts/mcp-http.md, quickstart)
**Tests**: required (Constitution VII: Principle III behaviour does not ship without tests).

## Phase 1: Setup

- [X] T001 Move `mcp~=1.30.0` from the `[mcp]` extra to `[project].dependencies`, drop the `hangar-mcp`
  script, re-lock `backend/uv.lock`, and confirm `uv lock --check` (backend/pyproject.toml, backend/uv.lock)

## Phase 2: Foundational (the door)

- [X] T002 Add `MCP_PATH` and `is_agent_path()` to `backend/src/hangar/auth/agent_tokens.py`; dispatch the
  agent branch on it in `backend/src/hangar/auth/forward_auth.py` (exact `/mcp` only); neutral
  untrusted-peer action text
- [X] T003 [P] Name `/mcp` in the `agent-access` posture warning (`auth/posture.py`) and the
  `agent_access` setting description/comment (`config.py`)
- [X] T004 Add `verification.start_background()` (strong-referenced asyncio task running
  `run_verification`) in `backend/src/hangar/services/verification.py`

## Phase 3: User Story 1 — agents use `/mcp` (P1)

- [X] T005 [US1] Rewrite `backend/src/hangar/mcp/tools.py` handlers server-side: `ToolContext(session,
  principal)`; same services and request bodies as `api/agent.py`; registry fields otherwise unchanged
- [X] T006 [US1] Rewrite `backend/src/hangar/mcp/server.py` server-side: `INSTRUCTIONS`,
  `tool_definition`, `error_result`, `allowed_tools(principal)`, `call(principal, name, args)` (unknown
  tool, invalid arguments, scope, service errors, internal errors, 256 KiB cap), `build_server()`
- [X] T007 [US1] Add `backend/src/hangar/mcp/http.py`: `create_session_manager()` (stateless, JSON,
  64 KiB) and `McpEndpoint` (POST only → 405 otherwise; Origin → 403)
- [X] T008 [US1] Wire `/mcp` in `backend/src/hangar/main.py`: manager on `app.state`, route before
  `_mount_spa`, `manager.run()` inside `lifespan`
- [X] T009 [US1] Remove `backend/src/hangar/mcp/__main__.py`; update `mcp/__init__.py` doc

## Phase 4: User Story 2 & 3 — boundary and bounds tests (P1/P2)

- [X] T010 [US2] `backend/tests/integration/test_mcp_http.py`: no/malformed/wrong-secret/revoked/expired/
  other-mode token → 401 before any tool runs; agent access off → 403; OIDC cookie session alone → 401;
  forward-auth untrusted peer → 403, identity mismatch → 403, forwarded allowed identity without token →
  401, trusted proxy + token → 200; Origin → 403; `/mcp/` is not the agent branch; a token in the query
  string is never honoured (analyze remediation)
- [X] T011 [US1] Same file: tools hidden by scope AND call refused (`missing_scope`, no verification row);
  unknown tool; invalid arguments; agreement of resolve/list/plan/verify results with
  `/api/v1/agent/`; verification started over MCP completes in the background
- [X] T012 [US3] Same file: 413 over 64 KiB; 400 batch; 405 GET/DELETE; 429 at the 121st request with
  `Retry-After`, other token unaffected, budget shared with REST; `response_too_large`; same-named repos
  across connections stay separate; SPA catch-all does not swallow `POST /mcp` (static dir set)
- [X] T013 [US1] Same file: the official SDK client (`streamable_http_client` + `ClientSession`) against a
  live uvicorn — resolve → list → plan → verify → cooldown → revoke → 401; transcript regenerated to
  `specs/016-mcp-http/contracts/transcript.md` under `HANGAR_WRITE_TRANSCRIPT=1`
- [X] T014 [US1] Retire `backend/tests/integration/test_mcp_stdio.py` (every assertion ported to T010–T013);
  move `_LiveHangar` to `backend/tests/integration/agent_support.py`

## Phase 5: User Story 4 — `hangar-fix` over HTTP (P2)

- [X] T015 [US4] Rewrite `backend/src/hangar/mcp/client.py` as `hangar-fix`'s bounded MCP-over-HTTP client
  (`load_config` rules unchanged; endpoint derivation; initialize/list/call; structured HTTP refusals)
- [X] T016 [US4] Point `backend/src/hangar/agent_workflow/hangar.py` (and `__init__.py`, `cli.py`,
  `instructions.md` wording) at the new client
- [X] T017 [US4] Port `backend/tests/unit/test_mcp_schemas.py` (tool definitions, config, client bounds:
  bearer-only, no redirects, 256 KiB, unreachable, HTTP refusal codes, endpoint derivation) and keep
  `backend/tests/unit/test_agent_workflow_rules.py` green; e2e suite `backend/tests/e2e_agent_workflow/`
  green over `/mcp`; a revoked token makes `hangar-fix` stop with `invalid_token`

## Phase 6: Polish & evidence

- [X] T018 [P] Docs: `docs/agent-mcp.md`, `docs/agent-workflow.md` (HTTP config for Claude Code/Codex,
  proxy bypass for `/mcp`, token required, never in URLs, migration from `hangar-mcp`); spec-008/010
  pointers; `CHANGELOG.md` [Unreleased]
- [X] T019 [P] Cross-spec touches kept minimal: `deploy/.env.example` comment, `CONTRIBUTING.md`
  `HANGAR_AGENT_ACCESS` row, `frontend/src/components/AgentAccess.tsx` copy
- [X] T020 Packaged evidence: `scripts/release/smoke_mcp.sh` + a step in `.github/workflows/image.yml`
- [X] T021 Ledger: update `AGENT-MCP-READONLY`, `AGENT-TOKEN-BOUNDARY`, `AGENT-FIX-WORKFLOW`; add
  `AGENT-MCP-HTTP`; render + check; file one owner-evidence issue (real client against a real
  deployment) and link it
- [X] T022 CLAUDE.md SPECKIT pointer → `specs/016-mcp-http/plan.md`
- [X] T023 Gates: `ruff check . && mypy && pytest`; `ruff check ../scripts`; `ruff format --check` on new
  files; `uv lock --check`; frontend `npm run lint && npm run build && npm test`; ledger + inventory checks
- [X] T024 Adversarial review of the auth boundary and the diff; regression test per confirmed defect

## Dependencies

T001 → everything. T002–T004 → T005–T009 → T010–T014. T015 → T016 → T017. T018–T022 after T009/T016.
T023/T024 last.
