# Contract: `POST /mcp` (MCP streamable HTTP, stateless, JSON responses)

## Request
- `POST /mcp`, `Content-Type: application/json`, `Accept: application/json, text/event-stream`,
  `Authorization: Bearer hgr_at_…` (the spec-008 agent token). Optional `MCP-Protocol-Version`.
- Body: ONE JSON-RPC 2.0 message, at most 64 KiB.
- No `Origin` header. No token in the URL (a token in a query string is never read).

## Refusals before MCP processing (same body as `/api/v1/agent/`)
| Condition | Status | `detail.code` |
|---|---|---|
| `HANGAR_AGENT_ACCESS` not true | 403 | `agent_access_disabled` |
| forward-auth: peer not the trusted proxy | 403 | `untrusted_peer` |
| forward-auth: identity header present and not allowed | 403 | `identity_mismatch` |
| token missing/malformed/unknown/wrong/revoked/expired/other mode/issuer gone | 401 | `invalid_token` |
| over 120 requests in 60 s for this token | 429 + `Retry-After` | `rate_limited` |
| `Origin` header present | 403 | `untrusted_peer` |
| method other than POST | 405 (`Allow: POST`) | — |
| body > 64 KiB | 413 | — |
| not one JSON-RPC message (e.g. a batch) | 400 (JSON-RPC error) | — |

## Methods
- `initialize` → server info `hangar`, the spec-008 `instructions`, capability `tools`.
- `tools/list` → the `TOOLS` entries whose scope the token holds (definitions unchanged from
  spec 008's `contracts/mcp-tools.md`).
- `tools/call` → `CallToolResult`: success has `structuredContent` = the same JSON the matching
  `/api/v1/agent/` endpoint returns, and a one-line summary; failure has `isError: true` and
  `structuredContent` = `{code, message, action, …}`:
  `unknown_tool`, `invalid_arguments`, `missing_scope`, any service error (`repo_not_found`,
  `stale_evaluation`, `rate_limited` cooldown, …), `response_too_large` (> 256 KiB),
  `unexpected_response` (internal failure; the exception text is not returned).
