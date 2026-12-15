# Research: Agent MCP Server (read-only release)

Anchors from the prompt point at `5ebdb64`; each was re-verified on `main` @ `ebe7da9`.

| Prompt reference | Current location (`ebe7da9`) | Finding |
|---|---|---|
| typed `determination`, `unknown_reason` | `backend/src/hangar/domain/models.py` (`Determination`, `UnknownReason`), `domain/policy.py::determination` | Present (spec 004). The overlay is applied *inside* `determination()`; verification must call it with no overlay to read the raw snapshot. |
| remediation kind | `domain/models.py::RemediationKind`, `kind_for_tier` | Present; per-connection tier via `Check.tier_for(granted_capabilities)`. |
| repo detail (UI truth) | `services/repo_detail.py::build_repo_detail`, `api/repos.py::repo_detail` | The UI's per-check `determination`, `unknown_reason`, `kind`, and `score` come from these; the agent path calls the same functions and a test compares them. |
| access boundary | `auth/forward_auth.py::ForwardAuthMiddleware`, `auth/oidc.py::_admits/session_valid` | One middleware dispatching on mode. `_admits` is reused to re-check the token issuer against the current OIDC allowlist. |
| sync / re-evaluation | `services/sync.py::SyncService.sync_connection`, `_upsert_repo` | Connection-wide by design; per-repo pieces are `provider.interrogate(connection, ref, previous=)` + `_upsert_repo`. Verification composes those two without editing the file. |
| provider observation (where a check looks) | `providers/inventory.py::observations_by_provider` (from each adapter's `OBSERVATIONS`) | Declared, provider-neutral data; used for plan evidence locations. |
| PR file content | `providers/github/adapter.py::_PR_FILES`, `_open_pr` | Built inside the adapter at write time, with no preview or base-SHA API → no reproducible proposal in this release. |
| mark merged | `domain/remediation.py::mark_merged` | Sets overlay `fixed` → `Determination.remediated`, never `verified_pass`. Verification ignores the overlay. |
| evaluated revision | `domain/models.py::Repo` | No field records the commit read → `observed_revision: null` + reason; follow-up depends on spec 006. |

## Decisions

### D1 — Local stdio adapter over a dedicated HTTP surface
- **Decision**: `hangar.mcp` runs where the agent runs and calls `/api/v1/agent/*`.
- **Rationale**: Provider credentials stay in Hangar; the network surface is six narrow
  endpoints (no generic proxy); MCP framing stays out of the server process (Constitution V).
- **Alternatives**: Streamable-HTTP MCP inside Hangar (a second, MCP-shaped door with its own
  auth story — rejected); exposing the existing UI API to the agent (unscoped, would be an
  unrestricted proxy — rejected).

### D2 — Agent tokens inside the existing middleware
- **Decision**: one branch in `ForwardAuthMiddleware` for the exact prefix `/api/v1/agent/`.
  Token in `Authorization: Bearer`. forward-auth keeps `_peer_trusted`; tokens bound to the
  issuing mode and re-checked against the issuer's current allowlist on every request.
- **Rationale**: The spec-003 boundary stays the single gate. A token cannot outlive the
  operator's own admission or a change of access posture, and a token minted while the
  instance ran unauthenticated (`disabled`) dies when protection is turned on.
- **Alternatives**: require both the SSO identity *and* the token in forward-auth (an agent
  cannot complete an interactive proxy login; rejected but recorded as the owner's choice);
  a separate middleware or router-level dependency (a second door; rejected).

### D3 — Digest storage
- **Decision**: `hgr_<12 hex id>_<43-char urlsafe secret>`; store `sha256(token)` hex; look up
  by id, compare digests with `hmac.compare_digest`.
- **Rationale**: 256-bit random secrets make a fast hash sufficient (no password stretching
  needed); the id prefix gives O(1) lookup and lets the UI name tokens without the secret.

### D4 — Evaluation id instead of stored evaluations
- **Decision**: `ev_` + first 24 hex of `sha256` over a canonical JSON of the snapshot fields
  the determinations use, the enabled policy entries and the repo's overlay rows.
- **Rationale**: Deterministic, no new table, and changes exactly when any finding could
  change. Cursors and plans carry it; mismatch → `stale_evaluation`.

### D5 — Verification semantics
- **Decision**: async row + background task; after = `determination(fresh_snapshot, check)`
  with no overlay; verdict map: `verified_pass`→`verified_pass`; `fail`→`still_failing`;
  `unknown`→`unknown`; `suppressed`→`suppressed`; no fresh snapshot→`unconfirmed`.
- **Rationale**: Prompt 06 is not done; the overlay can say "fixed" for a change the
  provider never confirmed. Only the fresh read is evidence.
- **Bounds**: one in flight per `(connection, repo)`, 60 s cooldown, 60 s timeout, no
  retries, 180 s stale-pending timeout, ≤32 check ids.

### D6 — Untrusted text
- **Decision**: `untrusted_*` fields; strip C0/C1 controls except space; truncate 300; redact
  token-shaped strings (`ghp_…`, `github_pat_…`, `gho_…`, `hgr_…`, `xox?-…`, `AKIA…`), PEM blocks
  and `scheme://user:pass@` credentials.

### D7 — MCP SDK
- **Decision**: official `mcp` 1.30.0, pinned `~=1.30.0` (MIT; repository
  modelcontextprotocol/python-sdk; the 1.x line is still released: 1.29.1 in 2026-08, 1.30.0 in
  2026-09). It uses the low-level `Server` with `list_tools` / `call_tool(validate_input=False)`,
  so the tool list can be filtered per token and output schemas come from our Pydantic models.
- **Rejected: 2.3.0** (the latest release). It depends on `httpx2`. authlib's OIDC client
  switches to `httpx2` whenever it can import it, so installing the extra into the server's
  environment (as CI does with `--all-extras`) silently changed the server's OIDC HTTP stack.
  It also broke three OIDC tests whose respx mocks only intercept `httpx`. This was found by
  the full gate run and is pinned by `test_the_mcp_extra_does_not_change_the_servers_http_stack`.
  Revisit 2.x together with Hangar's own move to `httpx2`.
- **Packaging**: optional extra `hangar[mcp]` + console script `hangar-mcp`; the server image
  is unchanged. CI installs all extras, so the adapter is tested on every PR.

### D8 — No write tool, no plan id
- **Decision**: no `fix:pr` scope, no tool 4, `plan_id`/`diff_preview` null with reasons.
  Issue filed for tool 4 + approval binding + preview seam (depends on #203 and spec 006).

### D9 — Status codes
- 401 token missing/invalid/expired/revoked/foreign-mode/issuer-no-longer-admitted (one
  generic message, no oracle); 403 `agent_access_disabled`, `untrusted_peer`,
  `missing_scope`, `identity_mismatch`; 404 `repo_not_found`, `connection_not_found`,
  `verification_not_found`, `check_not_in_policy`; 409 `ambiguous_remote`, `stale_evaluation`,
  `verification_in_progress`; 422 `invalid_remote`, `credentials_in_remote`, `invalid_check`,
  `invalid_cursor`; 429 `rate_limited`.
