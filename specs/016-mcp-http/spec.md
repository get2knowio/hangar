# Feature Specification: Hangar MCP over in-app streamable HTTP at `/mcp`

**Feature Branch**: `016-mcp-http`

**Created**: 2026-12-16

**Status**: Draft

**Input**: Owner decision (batch 7, verbatim intent): "Move Hangar's MCP server from the local stdio
adapter (spec 008, `backend/src/hangar/mcp/`, the `hangar-mcp` console script, the `[mcp]` extra) to
**in-app streamable HTTP at `/mcp`**, served by the Hangar app itself", following the pattern of the
owner's other apps (an `/mcp` endpoint behind a per-install bearer key; the proxy lets `/mcp` skip SSO
forward-auth because agents cannot do a browser login, but every request still needs
`Authorization: Bearer <key>`). For Hangar the bearer credential is the EXISTING spec-008 agent token;
no second key type.

Requirements given with the decision:

1. Same access boundary, no second door: `/mcp` authenticates exactly like `/api/v1/agent/` (same
   token verification, scopes, revocation, expiry, audit; same fail-closed posture in disabled,
   forward-auth and oidc). No token or a bad token is refused before any tool runs. A browser session
   or cookie must NOT authorize `/mcp`.
2. Scope enforced server-side on every call; `tools/list` shows only tools the token's scopes allow;
   tools call the same services the agent REST API uses, never a weaker path; `mcp/tools.py`'s `TOOLS`
   stays the single source of tool definitions so spec 012's tool slots in with no extra wiring.
3. The MCP SDK becomes a server dependency (lockfile and image consistent, `uv lock --check` passes).
   Mount the SDK's streamable-HTTP transport at `/mcp` (stateless JSON response mode preferred). Bound
   request size, response size and per-token rate. `/mcp` must not be swallowed by the SPA catch-all
   and must be listed where other API paths are, for proxies.
4. HTTP becomes the supported transport. Remove the stdio adapter and the `hangar-mcp` script unless
   something genuinely needs them; update the spec-010 `hangar-fix` helper to work with the HTTP
   endpoint. Document the migration.
5. Client config docs for Claude Code and Codex over HTTP; the reverse-proxy bypass for `/mcp`; the
   token stays required; tokens never go in URLs.
6. Deploy: touch `deploy/` only for what `/mcp` strictly needs.
7. Hermetic tests: no/bad/revoked/expired token, wrong scope (tool hidden AND call refused), cookie
   session alone refused, each access mode, same-named repos across connections, oversize requests,
   rate limit, agreement with the REST agent API. Port or retire the stdio tests honestly.
8. Ledger updated honestly; a real client against a real deployment is owner evidence.

## Clarifications

### Session 2026-12-16 (unattended; recommended answers auto-accepted)

- Q: Stateless or session-based streamable HTTP?
  → A: **Stateless, JSON response mode.** Every POST is one self-contained JSON-RPC request
  authenticated on its own; no `Mcp-Session-Id`, no server-held session that could outlive a revoked
  token, nothing to resume. Hangar's tools need no server-initiated messages, so the SSE stream is not
  needed: `GET` and `DELETE` on `/mcp` answer 405.
- Q: Keep a stdio bridge for clients that only speak stdio?
  → A: **No.** Both documented clients (Claude Code, Codex) speak streamable HTTP natively, and nothing
  in the repository needs the stdio adapter once `hangar-fix` talks HTTP. The adapter module, its
  `python -m hangar.mcp` entry and the `hangar-mcp` console script are removed; the migration is
  documented. A future bridge, if one is ever needed, would be a separate decision.
- Q: How does `hangar-fix` (spec 010) reach Hangar now?
  → A: It was calling the stdio adapter's own dispatcher, which made REST calls to `/api/v1/agent/`.
  It now calls the **same MCP tools over HTTP at `/mcp`** (JSON-RPC `initialize`, `tools/list`,
  `tools/call`), so the helper and an agent's MCP client exercise exactly the same server path. It keeps
  the same configuration variables (`HANGAR_MCP_URL`, `HANGAR_MCP_TOKEN[_FILE]`, `HANGAR_MCP_CA_BUNDLE`)
  and the same client bounds (30 s timeout, no retries, no redirects, 256 KiB response cap). An HTTP
  refusal (401/403/429) keeps its structured agent error code.
- Q: Does `/api/v1/agent/` (REST) stay?
  → A: **Yes, unchanged.** It is a documented, typed surface (OpenAPI), the Providers screen's token
  management lives beside it, and it is the reference the MCP results are tested against. The MCP
  server no longer depends on it (it calls the services directly).
- Q: How are HTTP-level refusals on `/mcp` shaped?
  → A: Exactly like `/api/v1/agent/`: HTTP 401/403/429 with `{"detail": {code, message, action}}`
  from the same middleware branch, before any MCP processing. Tool-level failures (scope, repo not
  found, stale evaluation, cooldown) are MCP `isError` results whose `structuredContent` is the same
  agent error the REST endpoint returns.
- Q: Browser-originated requests?
  → A: **Refused.** A request to `/mcp` carrying an `Origin` header is refused with 403, error code
  `untrusted_peer` (no new contract code) and a message saying browser requests are not accepted — the MCP transport
  spec requires origin validation against DNS rebinding, no legitimate agent client sends `Origin`, and
  the SPA never calls `/mcp`. Decision recorded for owner review.
- Q: What exact bounds?
  → A: Request body ≤ 64 KiB (413); one JSON-RPC message per request (a batch array is refused 400 by
  the SDK's message validation); a tool result whose structured content exceeds 256 KiB is replaced by
  a `response_too_large` error; the existing per-token budget (120 requests/min, shared with
  `/api/v1/agent/`, 429 with `Retry-After`) counts every `/mcp` POST. All are constants, not
  environment knobs (no new security-relevant variable).
- Q: The `[mcp]` extra?
  → A: Removed: `mcp~=1.30.0` moves into the server's dependencies (still the 1.x line — the 2.x SDK
  pulls in `httpx2`, which changes authlib's OIDC HTTP stack; spec 008 D7). `pip install hangar`
  provides `hangar-fix`.
- Q: Which paths does the agent branch own?
  → A: The exact path `/mcp` (no prefix, no trailing-slash variant) plus the existing `/api/v1/agent/`
  prefix. `/mcp/` and `/mcp/anything` are ordinary operator routes and get the ordinary boundary.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Point a coding agent at Hangar's `/mcp` (Priority: P1)

An operator enables agent access, issues a scoped token, and configures Claude Code (or Codex) with
`https://<host>/mcp` and an `Authorization: Bearer` header. The agent lists Hangar's tools and diagnoses
the repository it has checked out, with no local adapter process.

**Why this priority**: This is the decision itself; without it nothing else matters.

**Independent Test**: Against the real ASGI app (and a live uvicorn for the SDK client), an MCP client
initializes, lists exactly the tools the token's scopes allow, and calls each read tool.

**Acceptance Scenarios**:

1. **Given** agent access on and a `findings:read` + `verify` token, **When** an MCP client POSTs
   `initialize` then `tools/list` to `/mcp` with the bearer token, **Then** it receives the server
   instructions and the four tools.
2. **Given** the same token, **When** it calls `hangar_list_findings` for a repo, **Then** the result's
   `structuredContent` equals the REST `/api/v1/agent/repos/{c}/{r}/findings` response for the same
   evaluation.
3. **Given** a `findings:read`-only token, **When** it lists tools, **Then** `hangar_verify_fix` is
   absent, **and When** it calls `hangar_verify_fix` anyway, **Then** it gets an `isError` result
   `missing_scope` and no verification row is created.

### User Story 2 - The door stays shut (Priority: P1)

An attacker without a valid token — or with only the operator's browser session — tries `/mcp`.

**Why this priority**: Constitution III; a second, weaker door is a gate failure.

**Independent Test**: Hermetic requests to `/mcp` in each access mode.

**Acceptance Scenarios**:

1. No `Authorization`, a malformed token, a wrong secret, a revoked token, an expired token, a token
   issued under another access mode → 401 `invalid_token`, no tool runs.
2. Agent access off → 403 `agent_access_disabled`.
3. OIDC mode with a valid operator session cookie and no token → 401.
4. Forward-auth: a direct (untrusted-peer) request with a valid token → 403 `untrusted_peer`; a
   trusted-proxy request with a non-allowed identity header → 403 `identity_mismatch`; a trusted-proxy
   request with a forwarded allowed identity but no token → 401.
5. A request with an `Origin` header → 403.

### User Story 3 - Bounded and connection-scoped (Priority: P2)

**Acceptance Scenarios**:

1. A body over 64 KiB → 413; a JSON-RPC batch → 400; `GET /mcp` → 405.
2. The 121st request in a minute from one token → 429 `rate_limited` with `Retry-After`; another
   token is unaffected.
3. Two connections each holding a repo `acme/api`: a token scoped to connection A resolves and lists
   A's repo only; asking for B's repo returns `repo_not_found`.
4. A tool result over 256 KiB → `response_too_large` error, not a truncated payload.

### User Story 4 - The fix workflow keeps working over HTTP (Priority: P2)

A maintainer who uses `hangar-fix` (spec 010) upgrades: the helper now talks to `/mcp`, with the same
environment variables.

**Acceptance Scenarios**:

1. The spec-010 end-to-end suite (assess/patch/pr, verify after merge) passes with `hangar-fix` calling
   `/mcp` on a live Hangar.
2. A revoked token makes `hangar-fix` stop with `invalid_token`, never a stack trace or the token.

### Edge Cases

- `/mcp/` or `/mcp/x` reach the ordinary operator boundary (never the agent branch, never the SPA with
  agent rights).
- The SPA catch-all is registered after `/mcp`, so `POST /mcp` never returns `index.html`.
- A verification started over MCP completes in the background after the response, exactly as the REST
  202 path does; polling never re-reads.
- An unknown tool name → `unknown_tool` error result; bad arguments → `invalid_arguments`, before any
  service runs.
- An internal exception in a tool is logged by type and returned as a structured error without the
  exception text.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Hangar MUST serve MCP streamable HTTP at the exact path `/mcp` from the main app, in
  stateless JSON-response mode; `POST` only (`GET`/`DELETE` → 405).
- **FR-002**: Every `/mcp` request MUST pass through the same `ForwardAuthMiddleware` agent branch as
  `/api/v1/agent/`: the `HANGAR_AGENT_ACCESS` gate, forward-auth's trusted-peer and identity-header
  checks, bearer-token authentication (digest compare, revocation, expiry, access-mode binding, issuer
  allowlist, `last_used_at`), and the per-token rate limiter — all before any MCP processing.
- **FR-003**: A session cookie or forwarded identity MUST NOT authorize `/mcp`; only the token does.
- **FR-004**: The agent branch MUST own exactly `/mcp` and the `/api/v1/agent/` prefix; no other path
  accepts an agent token.
- **FR-005**: `tools/list` MUST list only tools whose `TOOL_SCOPES` scope the token holds; `tools/call`
  MUST re-check the scope server-side (`missing_scope`) and refuse unknown tools (`unknown_tool`).
- **FR-006**: Tool handlers MUST call the same service functions the `/api/v1/agent/` handlers call,
  validating inputs through the same request bodies (`ResolveBody`, `VerifyBody`) and returning the
  same contract models; results MUST equal the REST response for the same evaluation.
- **FR-007**: `hangar.mcp.tools.TOOLS` MUST remain the single source of tool definitions (name, title,
  description, schemas, annotations, handler, summary); the server MUST NOT list or dispatch a tool
  that is not in it.
- **FR-008**: `/mcp` MUST bound request bodies (64 KiB → 413), accept one JSON-RPC message per request,
  cap tool structured results at 256 KiB (`response_too_large`), and count every request against the
  shared per-token budget.
- **FR-009**: `/mcp` MUST refuse requests carrying an `Origin` header (403).
- **FR-010**: `mcp~=1.30.0` MUST be a runtime dependency; the `[mcp]` extra removed; `backend/uv.lock`
  consistent (`uv lock --check`); the image installs it from the lockfile.
- **FR-011**: The stdio adapter (`hangar.mcp.__main__`, stdio server, REST client) and the `hangar-mcp`
  console script MUST be removed; `hangar-fix` MUST call the MCP tools over HTTP at `/mcp` with the
  unchanged `HANGAR_MCP_*` variables and bounds, and surface HTTP refusals as structured codes.
- **FR-012**: `docs/agent-mcp.md` and `docs/agent-workflow.md` MUST give HTTP configuration for Claude
  Code and Codex, the proxy rule that `/mcp` bypasses SSO forward-auth like `/api/v1/agent/` (still the
  trusted proxy, identity header stripped), that the token stays required, that tokens never go in
  URLs, and a migration section for `hangar-mcp` users.
- **FR-013**: The access posture's `agent-access` warning, the `HANGAR_AGENT_ACCESS` setting text and
  the env documentation MUST name `/mcp` alongside `/api/v1/agent/`.
- **FR-014**: A verification started through `hangar_verify_fix` MUST run in the background after the
  response, through `verification.run_verification`, exactly as the REST 202 path.
- **FR-015**: Tests MUST cover FR-001..FR-014 hermetically; stdio-only tests are retired only where
  equivalent HTTP coverage exists.
- **FR-016**: The release ledger MUST describe the new transport honestly; real-client/real-deployment
  evidence is recorded as owner evidence in a linked issue.

### Key Entities

- **Agent token / principal** (spec 008, unchanged): the only credential on `/mcp`.
- **ToolSpec** (unchanged registry, new handler signature): `handler(ctx, args)` where `ctx` carries
  the authenticated principal and a database session.

## Success Criteria *(mandatory)*

- **SC-001**: An MCP client using only the SDK's streamable-HTTP client and a bearer header completes
  resolve → list → plan → verify against a live Hangar with no local adapter.
- **SC-002**: Every refusal scenario in User Story 2 is refused before any tool runs, in every mode.
- **SC-003**: MCP results equal the REST agent API's for the same evaluation.
- **SC-004**: The spec-010 end-to-end suite passes with `hangar-fix` over `/mcp`.
- **SC-005**: The packaged image answers `/mcp` (refusal without a token, tool list with one) in CI.

## Assumptions

- Claude Code (`claude mcp add --transport http … --header "Authorization: Bearer …"`) and Codex
  (`url` + `bearer_token_env_var`) send the configured header on every request; verifying that against
  a real deployment is owner evidence.
- Agent clients do not send `Origin`.
- `HANGAR_MCP_URL` keeps its meaning (Hangar's base URL); a value already ending in `/mcp` is accepted.
