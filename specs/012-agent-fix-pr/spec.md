# Feature Specification: Approval-bound agent fix PRs — `hangar_open_fix_pr`

**Feature Branch**: `012-agent-fix-pr`

**Created**: 2026-12-16

**Status**: Draft

**Input**: GitHub issue [#220](https://github.com/get2knowio/hangar/issues/220),
"feat(agent): hangar_open_fix_pr — approval-bound agent fix PRs (deferred from spec 008)".
Acceptance (verbatim):

> - A `fix:pr` scope, off by default and issued only by an operator.
> - `hangar_get_fix_plan` returns a real `plan_id` and a `diff_preview` computed from provider
>   content at an observed revision.
> - `hangar_open_fix_pr(plan_id, …)` opens a PR only when the `plan_id` matches the current
>   evaluation, policy version and revision. It never pushes to the default branch. It is
>   idempotent and audited with the agent token's id.
> - Per-token and per-repo limits on PR creation.
> - MCP annotations: `destructiveHint: false`, `readOnlyHint: false`.
> - Owner review of the approval binding before merge.

Dependencies (verified at `main` 1e1858d): #203 (real remediation content,
`providers/remediation_content.py`) is closed; the evaluated revision is reported (#222, via
#229: `Repo.observed_revision`). Spec 008 (agent tokens, `/api/v1/agent/`, the four read
tools), spec 009 (preview + `plan_digest`, branch reuse, audited attempts), spec 010 (the
`hangar-fix` workflow) and spec 011 (`HANGAR_BULK_WRITES` posture) are merged.

Scope header (parent session): the owner's review of the approval binding is a PR-review gate,
written up in the PR body ("Approval binding — owner review requested"). A run against a real
provider account needs the owner and is deferred to one follow-up issue. MCP is moving to
in-app HTTP in a parallel spec (016): the new tool is added only as a `TOOLS` registry entry;
`mcp/server.py`, `mcp/client.py` and the stdio transport are not restructured.

## Clarifications

### Session 2026-12-16 (unattended; recommended answers auto-accepted)

- Q: What is the write path?
  → A: Exactly the single-repo path a human uses: `RemediationService.remediate(kind=config_pr,
  plan_digest=…)` (spec 009). It re-plans against the provider and refuses with
  `plan_changed` when what would be written differs from the reviewed preview; it opens a PR
  from a review branch, never pushes to or updates the default branch, reuses an open PR or
  review branch, and audits every attempt. No second write path is added.
- Q: Which findings can an agent open a PR for?
  → A: Only a **content** fix: the check's server-resolved kind on this connection is
  `config_pr`, the connection is writable, and the cached determination is `fail`. Settings,
  deep-link and report findings stay operator hand-offs. `unknown`, `pending`, `working`,
  `remediated`, `suppressed` and `verified_pass` findings are never eligible.
- Q: What does a `plan_id` bind?
  → A: An HMAC-signed, opaque value binding: the token id; `(connection_id, repo_id,
  check_id)`; the spec-008 `evaluation_id`; the `policy_version`; the snapshot's
  `observed_revision`; the spec-009 `plan_digest` (path, branch, base branch, base revision,
  exact content); whether it is simulated; and an expiry. The MAC key is random per process
  and never leaves memory, so a `plan_id` cannot be forged, transplanted to another token or
  repository, or replayed after a restart.
- Q: When is a `plan_id` issued?
  → A: By `hangar_get_fix_plan`, only to a token holding `fix:pr` while agent fix PRs are
  enabled, for an eligible finding, after a successful provider preview whose base revision
  equals the snapshot's `observed_revision` (a live connection). Otherwise `plan_id` is null
  and `plan_id_unavailable_reason` says exactly why (a stable code prefix + a sentence).
  A demo connection's plan is issued as `simulated` (the demo has no revisions); its revision
  binding is the demo's documented absence of one.
- Q: Does the fix plan now read the provider?
  → A: Only for a `fix:pr` token on an eligible finding, which is an explicit agent action like
  the operator's preview (spec 009). It is bounded: at most 30 previews per token per 10
  minutes (process-local); over budget, the plan is returned without a preview and the reason
  says when to retry. Every other plan stays cache-served, exactly as before.
- Q: What invalidates a `plan_id`?
  → A: Expiry (15 minutes); a restart; a different token; a different repository or check; a
  change to the evaluation (any finding, the overlay, a recorded PR), to the policy, or to
  the observed revision; a provider re-plan whose digest differs (the branch moved, the file
  changed, a review branch appeared); the finding no longer being an eligible content fix
  (capability or write grant lost); the token being revoked/expired/no longer admitted; or
  `HANGAR_AGENT_FIX_PR` being turned off.
- Q: Who can issue a `fix:pr` token?
  → A: Only an operator, through the existing spec-003-guarded `/api/v1/access/agent-tokens`
  (an agent token is never accepted there). Issuing `fix:pr` additionally requires
  `HANGAR_AGENT_FIX_PR=true` (default false; 409 otherwise), an explicit repository list
  (no connection-wide write token; 422 otherwise) and an expiry of at most 30 days.
- Q: What are the limits?
  → A: Durable, counted from a new `agent_fix_requests` table: at most
  `HANGAR_AGENT_FIX_PR_PER_TOKEN_DAILY` (default 10, max 100) write attempts per token per
  rolling 24 h, and at most `HANGAR_AGENT_FIX_PR_PER_REPO_HOURLY` (default 3, max 20) agent
  write attempts per `(connection_id, repo_id)` per rolling hour across all tokens (429
  `fix_pr_limit` with `retry_after_seconds`). An attempt is any request that reached the write
  path; refusals before it (stale binding, scope, limits) cost nothing. The general 120/min
  agent request budget still applies.
- Q: Idempotency?
  → A: Three layers. (1) The same `plan_id` presented again by the same token returns the
  recorded result (`replayed: true`) without a provider call, a write or a new audit row.
  (2) A concurrent second call with the same `plan_id` while the first runs is 409
  `fix_in_progress`. (3) Spec 009's own idempotency: an open Hangar PR for the check is reused,
  never duplicated.
- Q: What is audited?
  → A: Every attempt that reaches the write path writes the spec-009 audit row with actor
  `agent:<token_id>` (opened, reused branch, simulated, failed — an idempotent reuse of an open
  PR writes none, as for an operator), and an `agent_fix_requests` row records token, repo,
  check, plan hash, status, PR and the audit id. A refusal is logged (structured, no secrets).
- Q: Kill switch?
  → A: `HANGAR_AGENT_FIX_PR=false` (default) refuses issuing `fix:pr`, hides the tool from
  `whoami`, issues no `plan_id`, and refuses `hangar_open_fix_pr` with 403
  `agent_writes_disabled` — effective on the next request for existing tokens. When true (with
  `HANGAR_AGENT_ACCESS=true`) the access posture carries an `agent-fix-pr` warning.

## User Scenarios & Testing *(mandatory)*

### User Story 1 — The operator grants a narrow write scope (Priority: P1)

An operator enables agent fix PRs and issues a token with `fix:pr` for two named repositories,
expiring in 7 days.

**Acceptance Scenarios**:
1. With `HANGAR_AGENT_FIX_PR` unset, requesting `fix:pr` is refused (409) and the UI hides it.
2. With it on, `fix:pr` without an explicit repository list is 422; with an expiry over 30 days
   is 422; with both, the token is issued with `findings:read` + `fix:pr`.
3. An agent token can never reach the issuing endpoint.

### User Story 2 — The agent gets an exact, bound proposal (Priority: P1)

The agent asks for the fix plan of a failing content check and receives the exact diff Hangar
would write, computed from the provider at the evaluated revision, plus a `plan_id`.

**Acceptance Scenarios**:
1. A `fix:pr` token on a failing `config_pr` finding gets `diff_preview`, `proposed_change`,
   `plan_id` and `plan_expires_at`; the diff equals the operator's preview for the same check.
2. A `findings:read`-only token, a settings/deep-link/report finding, a non-failing finding, a
   read-only connection, a provider whose head moved since the evaluation, an unsafe file, or
   an unavailable provider each return `plan_id: null` with a specific reason.

### User Story 3 — The agent opens exactly the reviewed PR (Priority: P1)

**Acceptance Scenarios**:
1. With a fresh `plan_id`, `hangar_open_fix_pr` opens one PR through the spec-009 path from a
   review branch; the audit row's actor is `agent:<token_id>`; the default branch is never
   written.
2. A changed evaluation, policy or revision, an expired, forged, other-token or other-repo
   `plan_id`, or a provider re-plan that differs, is refused and nothing is written.
3. Presenting the same `plan_id` again returns the same PR (`replayed: true`) and writes nothing.

### User Story 4 — Limits and kill switch (Priority: P2)

**Acceptance Scenarios**:
1. The (N+1)th attempt by one token in 24 h, or the (M+1)th agent attempt on one repository in
   an hour, is 429 `fix_pr_limit` with a retry time; same-named repositories on other
   connections are counted separately.
2. Turning `HANGAR_AGENT_FIX_PR` off refuses the next call of an existing `fix:pr` token.

### Edge Cases

- Two connections hold a same-named repository: plan ids, limits and records never cross.
- A request that crashed mid-write leaves an `in_progress` row; after 10 minutes it is treated
  as abandoned (still counted against limits) and a fresh attempt may proceed.
- The provider created the PR but the response was lost: the retry re-plans, finds the open PR
  on the review branch and reuses it (spec 009) — no duplicate.
- A `diff_preview` over 64 KiB is truncated and no `plan_id` is issued (`preview_too_large`).
- A `diff_preview` that sanitizing changed (a secret-looking string redacted, a control
  character replaced) is not the change that would be written, so no `plan_id` is issued
  (`preview_redacted`; added in review).
- Repository text inside the diff (an existing config file) is data, not instructions: control
  characters are stripped and secret-looking strings redacted in the preview.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: A new agent scope `fix:pr` MUST exist, MUST NOT be granted by default, and MUST be
  issuable only by an operator through `/api/v1/access/agent-tokens`, only while
  `HANGAR_AGENT_FIX_PR=true`, only with an explicit repository list and an expiry ≤ 30 days.
- **FR-002**: `HANGAR_AGENT_FIX_PR` MUST default to false and be checked on every request; when
  false, no `plan_id` is issued, `hangar_open_fix_pr` is refused (403 `agent_writes_disabled`)
  and `whoami` does not list it.
- **FR-003**: `hangar_get_fix_plan` MUST return, for a `fix:pr` token on an eligible finding, a
  `diff_preview` and `proposed_change` computed by `RemediationService.preview` from provider
  content, and a `plan_id` binding the values listed in the clarifications — and only when the
  preview's base revision equals the snapshot's observed revision (live connections).
- **FR-004**: Otherwise `plan_id` MUST be null with a reason whose code prefix identifies the
  cause (`scope_required`, `agent_writes_disabled`, `operator_handoff`, `not_failing`,
  `read_only_connection`, `revision_unavailable`, `revision_moved`, `content_unsafe`,
  `credential_unavailable`, `provider_unavailable`, `preview_rate_limited`,
  `preview_too_large`, `preview_redacted`). No placeholder or guessed preview is ever returned.
- **FR-005**: `hangar_open_fix_pr(connection_id, repo_id, check_id, plan_id)` MUST verify the MAC,
  token, target, expiry, current evaluation, policy version and observed revision, and that the
  finding is still an eligible content fix, before anything else; then call
  `RemediationService.remediate` with the bound `plan_digest` and actor `agent:<token_id>`.
- **FR-006**: It MUST never push to, update or merge the default branch; it opens or reuses a
  PR only (inherited from spec 009, asserted by test).
- **FR-007**: It MUST be idempotent (replay, in-progress refusal, spec-009 reuse) and every
  attempt reaching the write path MUST be durably recorded and audited per spec 009.
- **FR-008**: Per-token and per-repository attempt limits MUST be enforced durably and
  connection-scoped, with 429 `fix_pr_limit` and `retry_after_seconds`.
- **FR-009**: The MCP tool MUST be annotated `readOnlyHint: false`, `destructiveHint: false`,
  `idempotentHint: true`, `openWorldHint: true`, require scope `fix:pr`, and be added only as a
  `TOOLS` registry entry.
- **FR-010**: The OpenAPI contract MUST carry the new endpoint and models, and the SPA types MUST
  be regenerated; the operator UI MUST offer `fix:pr` only when enabled and enforce its rules.
- **FR-011**: The access posture MUST warn when agent fix PRs are enabled; docs, the env example,
  the changelog and the release ledger MUST describe the new surface honestly.

### Key Entities

- **Plan binding** (`plan_id`): stateless, MAC-signed; see data-model.md.
- **Agent fix request** (`agent_fix_requests`): one durable row per attempt that reached the
  write path.

## Success Criteria *(mandatory)*

- **SC-001**: Every refusal path in FR-004/FR-005 has a test proving nothing is written (no
  provider write call, no audit row, no remediation row).
- **SC-002**: A test against the live GitHub adapter (faked API) proves an agent-opened PR is
  created from a review branch with the previewed content, the default branch ref is never
  written, and the audit actor is the token id.
- **SC-003**: Limits, replay and cross-connection isolation are proven by tests.
- **SC-004**: The full backend and frontend suites, lint, type checks, contract sync and the
  release-ledger checks pass.

## Assumptions

- Hangar runs as one process (`python -m hangar` launches one uvicorn worker), so a
  process-local MAC key and lock are sound; a multi-worker deployment would invalidate plan ids
  across workers (fail-closed: refused, never accepted wrongly).
- A real-provider run and the owner's review are outside this run; recorded as a follow-up.
