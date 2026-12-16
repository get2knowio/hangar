# Contract: MCP tools exposed by `hangar-mcp`

Transport: stdio (JSON-RPC, MCP). Server name `hangar`. Configuration (environment of the
adapter process only):

| Variable | Required | Meaning |
|---|---|---|
| `HANGAR_MCP_URL` | yes | Base URL of the Hangar instance as the agent reaches it (e.g. `https://hangar.lan`); `http://` allowed only for loopback |
| `HANGAR_MCP_TOKEN` or `HANGAR_MCP_TOKEN_FILE` | one of | The agent token, or a file holding it |
| `HANGAR_MCP_CA_BUNDLE` | no | PEM bundle to trust for an internal CA |

Startup: `GET /agent/whoami`; a missing variable or rejected token exits with status 2 and a
message on stderr naming the cause (never the token).

| Tool | Listed when token has | Annotations | Input | Output (`structuredContent`) |
|---|---|---|---|---|
| `hangar_resolve_repo` | `findings:read` | readOnly, idempotent, closed-world | `{remote_url: str, connection_id?: str}` | `ResolveResult` |
| `hangar_list_findings` | `findings:read` | readOnly, idempotent, closed-world | `{connection_id, repo_id, cursor?, determinations?: [enum], limit?: 1..100}` | `FindingsPage` |
| `hangar_get_fix_plan` | `findings:read` | readOnly, idempotent, closed-world | `{connection_id, repo_id, check_id, evaluation_id}` | `FixPlan` |
| `hangar_verify_fix` | `verify` | not readOnly, not destructive, idempotent, open-world | `{connection_id, repo_id, check_ids: [str] (1..32), expected_revision?, verification_id?}` | `Verification` |

`hangar_verify_fix` with `verification_id` polls (GET) and never starts a new read; without it
it requests one (POST).

Result: `content` = one text block with a concise summary (≤ ~600 chars; counts, outcome,
next step); `structuredContent` = the Hangar response verbatim (validated against the output
schema). Errors: `isError: true`, text `"<code>: <message> Next: <action>"`, and
`structuredContent` = the error object `{code, message, action, …}` (the declared output schema
is not applied to error results).

Bounds: 30 s per HTTP call, no retries, 256 KiB maximum response (`response_too_large`),
unreachable Hangar → `hangar_unreachable`.

Hidden by design: `hangar_open_fix_pr` (deferred; issue linked in `docs/agent-mcp.md`).
