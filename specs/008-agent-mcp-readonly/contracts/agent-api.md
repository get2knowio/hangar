# Contract: agent HTTP surface

All paths are under `/api/v1` and are also described in
`specs/001-fleet-control-plane/contracts/openapi.yaml` (tags `agent`, `agent-access`). The
Pydantic models in `backend/src/hangar/agent_contract.py` are the executable form of this
document and are reused as the MCP tool output schemas.

## Operator endpoints (normal spec-003 access; an agent token is NOT accepted here)

| Method & path | Body / result |
|---|---|
| `GET /access/agent-tokens` | `{agent_access_enabled, agent_auth, max_expiry_days, scopes_available, tokens: [AgentTokenInfo]}` — never the secret or digest; `AgentTokenInfo.suspended_reason` is `agent_access_off` or `platform_managed` for a suspended token |
| `POST /access/agent-tokens` | body `{name, connection_ids[≥1], repos?: [{connection_id, repo_id}], scopes?: ["findings:read", "verify"], expires_in_days?: 1..90 (default 30)}` → 201 `{token: "hgr_…" (shown once), info: AgentTokenInfo}`; 409 `{detail: {code: "agent_tokens_platform_managed", message}}` when `HANGAR_AGENT_AUTH=platform` (checked first); 409 when agent access is disabled; 422 unknown scope/connection/repo or bad expiry |
| `DELETE /access/agent-tokens/{token_id}` | → `{info}` with `revoked_at`; idempotent; 404 unknown id; works in platform mode too |
| `GET /access/agent-access` | `AgentAccessSetting`: the switch, `agent_auth`, `service_token_configured`, `service_token_verify`, `service_token_scope` (`{source, all_connections, connection_ids, verify, environment_verify, updated_at, updated_by}`, null when no service token is configured) |
| `PUT /access/agent-access/service-token` | body `{all_connections, connection_ids[≤50], verify}` → `AgentAccessSetting`; audited; 409 when no service token is configured; 422 unknown connection, or connections named with `all_connections: true` |

## Agent endpoints (agent token required on every call)

Header: `Authorization: Bearer hgr_<id>_<secret>`.

| Method & path | Scope | Result |
|---|---|---|
| `GET /agent/whoami` | any valid token | `AgentWhoami`: token id/name, scopes, connections in scope, repo restriction, expiry, `tools` the scopes allow |
| `POST /agent/resolve` | `findings:read` | body `{remote_url, connection_id?}` → `ResolveResult` |
| `GET /agent/repos/{connection_id}/{repo_id}/findings` | `findings:read` | query `determinations` (CSV of `fail,unknown,suppressed,working,pending,remediated,verified_pass`; default `fail`), `cursor`, `limit` (1–100, default 50) → `FindingsPage` |
| `GET /agent/repos/{connection_id}/{repo_id}/checks/{check_id}/plan` | `findings:read` | query `evaluation_id` (required) → `FixPlan` |
| `POST /agent/repos/{connection_id}/{repo_id}/verifications` | `verify` | body `{check_ids[1..32], expected_revision?}` → 202 `Verification` (`status: pending`) |
| `GET /agent/verifications/{verification_id}` | `verify` | `Verification` (never re-reads the provider) |

## Error envelope

Every agent-facing error body is `{"detail": {"code", "message", "action",
"retry_after_seconds"?, "current_evaluation_id"?, "verification_id"?, "candidates"?}}`.

| HTTP | code | When |
|---|---|---|
| 401 | `invalid_token` | missing, malformed, unknown, wrong secret, expired, revoked, issued under another access mode, issuer no longer admitted (one message for all); under `HANGAR_AGENT_AUTH=platform`, any bearer other than the service token, issued or not (one message for all) |
| 403 | `agent_access_disabled` | `HANGAR_AGENT_ACCESS` not `enabled` |
| 403 | `untrusted_peer` | forward-auth and the peer is not the trusted proxy |
| 403 | `identity_mismatch` | forward-auth identity header present but not the allowed operator |
| 403 | `missing_scope` | token lacks the scope this endpoint needs |
| 404 | `repo_not_found` | repo absent or outside the token's inventory |
| 404 | `check_not_in_policy` | check unknown or disabled in policy |
| 404 | `verification_not_found` | id unknown or owned by another token |
| 409 | `ambiguous_remote` | several matches; `candidates` lists `{connection_id, connection_label, repo_id}` |
| 409 | `stale_evaluation` | cursor/plan evaluation id ≠ current; `current_evaluation_id` given |
| 409 | `verification_in_progress` | one pending for this repo; `verification_id` given |
| 422 | `invalid_remote`, `credentials_in_remote`, `invalid_check`, `invalid_cursor`, `invalid_determination` | bad input (credentials never echoed) |
| 429 | `rate_limited` | per-token budget or per-repo verification cooldown; `retry_after_seconds` + `Retry-After` |

## Key response shapes (abridged; see `agent_contract.py`)

- `FindingsPage`: `evaluation_id, connection_id, repo_id, provider, simulated, default_branch,
  observed_revision (null), observed_revision_unavailable_reason, policy_version,
  evaluated_at, freshness {stale, age_seconds, stale_after_seconds}, score (ScoreBreakdown),
  coverage_pct, counts {fail, unknown, suppressed, working, pending, remediated,
  verified_pass}, compliance_established, compliance_note, filter, findings [AgentFinding],
  next_cursor, total_matching, untrusted_description`.
- `AgentFinding`: `check_id, label, group, determination, unknown_reason, status, kind,
  evidence, open_pr_url, open_pr_number, doc_url, untrusted_suppression_reason`.
- `FixPlan`: `evaluation_id, check {id,label,group,doc_url}, kind, determination,
  unknown_reason, observed {evidence, determination, provider_observation, provider_fallback,
  provider_evaluates, open_pr_url}, expected_rule, effective_policy {enabled, severity,
  params}, override {suppressed, untrusted_reason}, provider_constraints {effective_kind,
  native_kind, read_only, missing_capabilities}, handoff {to_operator, reason, side_effects,
  deep_link_url}, prerequisites[], suggested_steps[], validation_steps[], plan_id (null),
  plan_id_unavailable_reason, diff_preview (null), diff_preview_unavailable_reason, simulated`.
- `Verification`: `verification_id, status, outcome, error_code, connection_id, repo_id,
  check_ids, requested_at, completed_at, retry_after_seconds, fresh_snapshot, evaluated_at,
  simulated, revision {expected, observed, status}, checks [{check_id, before, after,
  verdict, note}], remaining_failures [check_id], guidance`.
