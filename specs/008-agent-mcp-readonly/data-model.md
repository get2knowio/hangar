# Data Model: Agent MCP Server (read-only release)

## `agent_tokens` (new table, `AgentTokenRow`)

| Column | Type | Notes |
|---|---|---|
| `id` | `String(32)` PK | Public id, `at_` + 12 hex. Appears inside the plaintext token. |
| `name` | `String(64)` | Operator label, e.g. "laptop claude". |
| `token_hash` | `String(64)` | Hex SHA-256 of the full plaintext token. The plaintext is never stored. |
| `scopes` | `JSON` list | Subset of `findings:read`, `verify`; always contains `findings:read`. |
| `connection_ids` | `JSON` list | Non-empty; each existed at issue. |
| `repos` | `JSON` list, nullable | `[{connection_id, repo_id}]`; null = every repo of the listed connections. |
| `issued_by` | `String(128)` | Actor that issued it (spec-003 identity). |
| `issuer_sub` | `String(256)`, nullable | OIDC `sub` at issue (allowlist re-check). |
| `issuer_groups` | `JSON`, nullable | OIDC groups at issue (allowlist re-check). |
| `issued_access_mode` | `String(16)` | `forward-auth`/`oidc`/`disabled`; token dead under any other mode. |
| `created_at`, `expires_at` | `DateTime(tz)` | Expiry mandatory (1–90 days). |
| `revoked_at`, `revoked_by` | nullable | Set by revoke; idempotent. |
| `last_used_at` | `DateTime(tz)`, nullable | Updated at most once a minute. |

## `agent_verifications` (new table, `AgentVerificationRow`)

| Column | Type | Notes |
|---|---|---|
| `id` | `String(32)` PK | `vf_` + 16 hex. |
| `token_id` | `String(32)` | Requesting token (attribution; no FK so a deleted token keeps history). |
| `connection_id`, `repo_id` | `String(64)`, `String(128)` | Always the pair. Indexed together. |
| `check_ids` | `JSON` list | Requested checks (≤32). |
| `expected_revision` | `String(64)`, nullable | |
| `observed_revision` | `String(64)`, nullable | head commit the fresh read evaluated; null for demo connections or when undeterminable (#222, migration `a1d5e7c3f9b2`) |
| `status` | `String(16)` | `pending` → `completed` \| `failed`. |
| `outcome` | `String(16)`, nullable | `verified` \| `not_verified` \| `inconclusive` (completed only). |
| `error_code` | `String(48)`, nullable | `provider_unavailable`, `credential_unavailable`, `timed_out` (the read exceeded 60 s), `abandoned` (a pending row older than 180 s; exempt from the cooldown, as are `credential_unavailable` and `repo_gone`), `repo_gone`, `internal_error`; or, on a completed row, `no_fresh_snapshot` / `revision_unconfirmed` / `revision_mismatch` (#222). |
| `before` | `JSON` | `{check_id: {determination, unknown_reason}}` from the cached snapshot + overlay. |
| `after` | `JSON`, nullable | `{check_id: {determination, unknown_reason, verdict}}` from the fresh snapshot, no overlay. |
| `fresh_snapshot` | `Boolean` | True only when the adapter returned a snapshot that was stored. |
| `evaluated_at` | `DateTime(tz)`, nullable | Timestamp of the stored fresh snapshot. |
| `requested_at`, `completed_at` | `DateTime(tz)` | |

Migration: `e8a6c0de4a11_add_agent_tokens.py`, `down_revision = "f6a7b8c9d0e1"` (re-pointed after spec 006 merged), creates both
tables and an index on `agent_verifications(connection_id, repo_id)`; downgrade drops them.

## Derived (not stored)

- **Evaluation id**: `ev_<24 hex>` = sha256 over canonical JSON of `{connection_id, repo_id,
  last_evaluated_at, fails, unknowns, unknown_reasons, evaluated, suppressions, policy
  entries (enabled ones), overlay rows for the repo}`.
- **Policy version**: `pv_<16 hex>` = sha256 over the policy's entries.
- **Agent principal** (request state): token id, name, scopes, connection ids, repo set.
