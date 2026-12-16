# Implementation Plan: Approval-bound agent fix PRs (`hangar_open_fix_pr`)

**Branch**: `012-agent-fix-pr` | **Date**: 2026-12-16 | **Spec**: [spec.md](spec.md)
**Input**: issue #220; foundations specs 008, 009, 010, 011 (all merged at `main` 1e1858d).

## Summary

Add the deferred agent write tool. `hangar_get_fix_plan` gains, for a `fix:pr` token, a real
spec-009 preview (diff + proposed change) and an HMAC-bound `plan_id`; a new endpoint
`POST /api/v1/agent/repos/{c}/{r}/checks/{k}/fix-pr` (MCP `hangar_open_fix_pr`) verifies the
binding and calls the very `RemediationService.remediate` an operator's click uses, with the
bound `plan_digest` and actor `agent:<token_id>`. Off by default (`HANGAR_AGENT_FIX_PR`), operator-
issued, repo-listed, short-lived tokens; durable per-token and per-repo limits from a new
`agent_fix_requests` table (migration `f2a9c4e7b1d3`, on head `b1c2d3e4f5a6`).

## Technical Context

Python 3.13 / FastAPI / SQLAlchemy async / Alembic (backend); React + TS (frontend, one
component). Tests: pytest (TestClient, respx, demo provider), vitest. No new dependency.

## Grounding — current code at `main` 1e1858d (prompt anchors re-verified)

| Anchor | Where | Effect on this plan |
|---|---|---|
| `FixPlan.plan_id` / `diff_preview` always null with reasons | `services/agent_findings.py:91-98, 757-760` | Replaced by a computed binding or a specific reason. |
| `AgentScope` has only `findings:read`, `verify` | `agent_contract.py:25-29` | Add `fix_pr = "fix:pr"`. |
| `TOOL_SCOPES` | `agent_contract.py:59-64` | Add `hangar_open_fix_pr → fix:pr`. |
| Token issuance strips unknown scopes, keeps verify | `api/agent_tokens.py:94-97` | Add fix:pr gate (setting, repos, expiry). |
| `RemediationService.preview` / `.remediate(plan_digest=…)` | `domain/remediation.py:147-169, 197-250` | The only write path; reused unchanged. |
| `plan_digest` material | `providers/base.py:304-322` | Bound inside `plan_id`. |
| GitHub `plan_correction` reads base head SHA | `providers/github/adapter.py:756-830` | `base_revision` compared with `Repo.observed_revision`. |
| GitHub `_open_pr` never updates a ref | `providers/github/adapter.py:~975-1040` | Asserted again for the agent path. |
| `observed_revision()` | `services/agent_findings.py:80-88` | Binding component. |
| `evaluation_id()`, `policy_version()` | `services/agent_findings.py:351-376` | Binding components. |
| Audit has no `connection_id` | `persistence/models.py:226-238` | Per-repo limit needs its own connection-scoped table. |
| Posture warnings | `auth/posture.py:137-151` | Add `agent-fix-pr`. |
| `HANGAR_BULK_WRITES` off-by-default posture | `config.py:198-205` | Same posture for `HANGAR_AGENT_FIX_PR`. |
| MCP tools registry | `mcp/tools.py` `TOOLS` | One new entry; handler uses existing `client.request`/`segment` (coordination with spec 016: server/client untouched). |
| `hangar-fix` uses `READ_TOOLS` only | `agent_workflow/hangar.py:17-19` | Unchanged; docstring and docs corrected. |

## Constitution Check

| Principle | How this plan complies |
|---|---|
| I. Provider-agnostic, connection-scoped | No platform strings; plan binding, limits and records keyed by `(connection_id, repo_id)`. |
| II. Human-triggered, PR-first (gate) | The agent can only open a PR for a change a human-issued, repo-listed, opt-in token permits, through the operator's own PR-first path; never a push, merge, or settings write. Every attempt audited. See research D1 — the "human-triggered" rule is satisfied by operator delegation; flagged for owner review. |
| III. Fail closed (gate) | Off by default; MAC-verified, expiring, token-bound binding; same `/api/v1/agent/` door and middleware; credential attached before the provider call; documented knobs only, bounded. |
| IV. Checks are data | No check logic changes. |
| V. Simplicity | One table, no new service or dependency. |
| VI. Rate-limit discipline | Previews bounded per token; write attempts bounded per token and per repo. |
| VII. Typed contracts | Pydantic models → OpenAPI → `gen:api`; contract sync test extended. |
| VIII. Honest state (gate) | No preview is fabricated; demo plans labelled `simulated`; a null `plan_id` always carries its reason; replay returns the recorded result, flagged `replayed`. |

## Project Structure

```
backend/src/hangar/agent_contract.py            scope, codes, models
backend/src/hangar/services/agent_fix_pr.py     NEW: binding, preview, open, limits
backend/src/hangar/services/agent_findings.py   fix_plan → binding hook
backend/src/hangar/api/agent.py                 POST …/fix-pr; whoami gating
backend/src/hangar/api/agent_tokens.py          fix:pr issuance rules
backend/src/hangar/config.py                    3 settings
backend/src/hangar/auth/posture.py              warning
backend/src/hangar/persistence/models.py        AgentFixRequestRow
backend/src/hangar/migrations/versions/f2a9c4e7b1d3_agent_fix_requests.py
backend/src/hangar/mcp/tools.py                 TOOLS entry
frontend/src/components/AgentAccess.tsx         fix:pr option
specs/001-fleet-control-plane/contracts/openapi.yaml
docs/agent-mcp.md, docs/agent-workflow.md, deploy/.env.example, CHANGELOG.md, docs/release/*
```

## Phases

0. research.md (decisions D1–D8). 1. data-model.md, contracts/, quickstart.md.
2. tasks.md. Implementation inline (no Agent tool in this run), then inline adversarial review.

## Risks

- Multi-worker deployments would split the MAC key (fail-closed refusals). Documented.
- Provider reads at plan time cost quota: bounded per token.

## Analysis (speckit-analyze, auto-remediated)

| ID | Category | Finding | Remediation |
|---|---|---|---|
| A1 | Coverage | Every FR maps to a task: FR-001→T004/T012, FR-002→T001/T005/T010/T013, FR-003/4→T007/T008/T013/T014, FR-005..8→T009/T013/T014, FR-009→T011, FR-010→T016/T017, FR-011→T006/T018/T019. | none needed |
| A2 | Consistency | Spec clarification said "write attempts"; data-model statuses must include every outcome counted. | `plan_changed`, `failed`, `abandoned` are statuses and all rows count (data-model). |
| A3 | Constitution II | Agent-initiated PR vs "operator-initiated" could read as a violation of a non-waivable gate. | Recorded as research D1 and raised for the owner in the PR body; the design keeps a human merge and operator issuance. |
| A4 | Ambiguity | "idempotent" for a retry after the evaluation changed (overlay now `pending`). | Replay by plan hash precedes staleness checks (spec clarification, T009 order). |
| A5 | Coordination | Spec 016 moves MCP transport. | Tool added as a registry entry only (D8, T011). |
| A6 | Deferral | Real-provider proof needs owner accounts. | T020 files one issue; ledger claim stays `unverified`. |
