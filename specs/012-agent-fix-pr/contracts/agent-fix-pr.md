# Contract — agent fix PRs (spec 012)

The machine-readable contract is `specs/001-fleet-control-plane/contracts/openapi.yaml`,
pinned to `hangar.agent_contract` by `tests/unit/test_agent_contract_sync.py`.

## Scope

`fix:pr` — added to `AgentScope`. Issued only with `HANGAR_AGENT_FIX_PR=true`, an explicit
`repos` list, `expires_in_days ≤ 30`. Implies `findings:read`.

## `GET /api/v1/agent/repos/{c}/{r}/checks/{k}/plan` (changed)

`FixPlan` adds `proposed_change: ProposedChange | null` and `plan_expires_at: datetime | null`.
`plan_id` / `diff_preview` are set as described in spec FR-003/FR-004; reasons use the code
prefixes listed there (`<code>: <sentence>`).

`ProposedChange`: `path, base_branch, base_revision, branch, title, existing, side_effects[],
existing_pr_url, plan_digest, simulated`.

## `POST /api/v1/agent/repos/{c}/{r}/checks/{k}/fix-pr` (new; scope `fix:pr`)

Body `OpenFixPrBody { plan_id: str (1..2048) }`. 200 → `FixPrResult`:
`status (opened|reused_branch|already_open|simulated), connection_id, repo_id, check_id,
pr_url, pr_number, branch, simulated, replayed, request_id, guidance`.

Errors (`AgentProblem` detail): 403 `missing_scope` / `agent_writes_disabled`; 404
`repo_not_found`; 422 `invalid_plan`; 409 `plan_expired`, `stale_evaluation`
(+`current_evaluation_id`), `policy_changed`, `revision_changed`, `not_fixable`,
`plan_changed`, `fix_in_progress`, `content_unsafe`, `credential_unavailable`; 429
`fix_pr_limit` / `rate_limited` (+`retry_after_seconds`); 502 `correction_failed`.

## `GET /api/v1/access/agent-tokens` (changed)

`AgentTokenList` adds `agent_fix_pr_enabled: bool` and `fix_pr_max_expiry_days: int`;
`scopes_available` omits `fix:pr` while disabled.

## MCP tool `hangar_open_fix_pr`

Input `{connection_id, repo_id, check_id, plan_id}` (extra forbidden). Output `FixPrResult`.
Annotations: `readOnlyHint: false`, `destructiveHint: false`, `idempotentHint: true`,
`openWorldHint: true`. Listed only when `whoami.tools` includes it (scope held and enabled).
