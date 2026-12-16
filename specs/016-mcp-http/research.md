# Research: MCP over in-app HTTP (spec 016)

## D1 — Transport mode: stateless + JSON responses
- **Decision**: `StreamableHTTPSessionManager(stateless=True, json_response=True)`.
- **Rationale**: each POST is authenticated on its own by the middleware; no server session can outlive
  a revocation; no SSE stream to hold open; the SDK marks a stateless session initialized, so a client
  may call `tools/list` directly. Measured in a spike against `mcp==1.30.0`: `initialize`/`tools/list`
  answer `application/json`; a batch array is refused 400 by `JSONRPCMessage` validation; an over-limit
  body is refused 413 by the SDK's `RequestBodyLimitMiddleware`; `GET /mcp` opens a standalone SSE
  stream that never ends — so Hangar answers GET/DELETE with 405 itself.
- **Alternatives**: stateful sessions (needs `Mcp-Session-Id` bookkeeping and per-session owner checks;
  no benefit for four request/response tools); SSE transport (deprecated).

## D2 — Where the token is checked
- **Decision**: in the existing `ForwardAuthMiddleware` agent branch, by exact path `/mcp`.
- **Rationale**: one lock for both agent doors; refusal happens before routing, so no MCP code runs for an
  unauthenticated request. The principal reaches tool handlers through `request.state.agent`, which the
  SDK exposes as `server.request_context.request` (verified in the spike).
- **Alternatives**: the SDK's `auth` / `TokenVerifier` (OAuth resource-server model; would be a second,
  differently-behaving verifier and needs metadata endpoints) — rejected as a second door.

## D3 — How tools reach data
- **Decision**: call the agent services (`agent_findings`, `verification`) with the principal, building
  the REST request bodies for identical validation.
- **Alternatives**: loop back over HTTP to `/api/v1/agent/` (double authentication and double rate-limit
  counting, a self-HTTP hop); rejected.

## D4 — `hangar-fix`
- **Decision**: a small JSON-RPC client of `/mcp` (httpx), not the SDK client.
- **Rationale**: HTTP refusals (401/403/429) must reach the helper as structured codes
  (`invalid_token`, `rate_limited`); the SDK client turns them into a bare `HTTPStatusError`. The
  helper keeps spec 008's client bounds. Interoperability with the official SDK client is proved
  separately by a test that drives `/mcp` with `streamable_http_client` + `ClientSession`.

## D5 — Background verification
- **Decision**: `verification.start_background(id)` creates an asyncio task (held in a module set until
  done) running `run_verification`, which never raises. REST keeps `BackgroundTasks`.
- **Rationale**: an MCP tool result is the HTTP response; there is no FastAPI `BackgroundTasks` in the
  SDK's handler. `run_verification` opens its own session and is idempotent on non-pending rows.

## D6 — Bounds
64 KiB request (tool arguments are < 8 KiB at their schema maxima); 256 KiB structured result (spec 008's
adapter cap, now enforced server-side); shared 120/min/token budget. Constants, not env vars.

## D7 — Origin
Refuse any request carrying `Origin` (MCP transport spec: servers MUST validate Origin against DNS
rebinding). Agent CLIs do not send it; the SPA never calls `/mcp`. Owner decision flagged.

## D8 — Dependency
`mcp~=1.30.0` to `[project].dependencies`; the extra and `hangar-mcp` script removed; `uv lock`
re-run; the image's `uv export --locked --no-dev` picks it up with hashes. The 1.x pin stays (spec 008
D7: 2.x pulls `httpx2`, which authlib prefers).
