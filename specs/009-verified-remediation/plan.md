# Implementation Plan: Verified Remediation

**Branch**: `009-verified-remediation` | **Date**: 2026-12-16 | **Spec**: [spec.md](spec.md)

## Summary

Replace the locally decided "Mark merged → pass" with provider reconciliation for live
connections: read the PR, record merge evidence, then evaluate the check afresh and record that
verification separately. Only the fresh, overlay-free evaluation can make a live finding pass.
Add an exact-change preview bound to the apply by a digest, retry-safe branch reuse that
preserves user edits, valid content for every PR-tier check (#203), settings read-back with
partial completion, and structured audit outcomes. Demo connections keep a clearly labelled
simulation.

## Technical Context

**Language/Version**: Python 3.12+ (FastAPI, SQLAlchemy async, githubkit, httpx); TypeScript
(React 18, TanStack Query, Vite, vitest).
**Storage**: SQLite (Postgres optional). One Alembic migration adding nullable columns to
`remediations` and `audit_log`, plus a data step converting legacy live `fixed` rows.
**Testing**: pytest (TestClient, respx, demo provider, `FakeProvider`); vitest.
**Constraints**: Reads never hit the provider (preview and reconcile are explicit operator
actions, not page reads). One reconcile per `(connection, repo, check)` at a time; one fresh
read per reconcile at most, 60 s timeout, no retry.
**Scale**: single repo per action; bulk unchanged.

## Grounding — prompt anchors checked against `main` 535749f

The prompt's links point at `5ebdb64`. At `535749f`:

| Prompt / ledger anchor | Current location | Note |
|---|---|---|
| GitHub placeholder content (`adapter.py:391-396`) | `providers/github/adapter.py:673-680` (`_open_pr`) | still placeholder |
| Gitea placeholder content (`gitea/adapter.py:161-166`) | `providers/gitea/adapter.py:215-224` | still placeholder; no `contributing` path |
| `mark_merged` (`remediation.py:174-205`) | `domain/remediation.py:177-205` | local-only |
| overlay (`policy.py:55-78`) | `domain/policy.py:59-84` (`determination`) | `fixed` → `remediated` counts as a pass |
| settings PATCH | `providers/github/adapter.py:623-643` (`_apply_settings`) | no read-back; service stores `fixed` |
| fresh read for agents | `services/verification.py:224-318` (`run_verification`) | reused via a new shared helper |
| observed revision | `domain/models.py:390-396`, detection | recorded as `verified_revision` |
| merge endpoint | `api/repos.py:166-190` | becomes a reconcile alias |
| UI | `frontend/src/components/RemediationControl.tsx` | gains preview + reconcile |

## Constitution Check

| Principle | How this plan complies |
|---|---|
| I Provider-agnostic | New adapter verbs (`plan_correction`, `pull_request_status`) on the `RepoProvider` Protocol; content templates are provider-neutral; paths stay in adapters; demo implements the same verbs. No platform string enters domain/services. |
| II PR-first, human-triggered | Every write is still operator-triggered; content only via review branch + PR; no ref update, no force, no auto-merge; idempotent; every attempt audited with actor. Settings remain scoped writes. Read-only collapses to deep-link. |
| III Fail closed | Credential attached before every provider call (preview, remediate, reconcile); a missing/unreadable credential refuses; no new env var; isolation drill refuses live calls. |
| IV Checks are data | No check changes; content generation keyed by check id in the provider layer. |
| V Simplicity | No new service or table; nullable columns only. |
| VI Resilience | Provider errors degrade to recorded `*_unavailable` outcomes; bounded single read; reads never call the provider. |
| VII Typed contracts | OpenAPI updated; frontend types regenerated; structured `remediation` object and audit `outcome`; no display-string parsing. |
| VIII Honest state | Pass only from a fresh overlay-free evaluation; legacy live `fixed` converted; overlay loader ignores `fixed` on live connections; simulation labelled. |

Gate: PASS (no Complexity Tracking entries).

## Project Structure

```text
backend/src/hangar/
  domain/models.py                 # RemediationState + outcomes; Remediation fields
  domain/policy.py                 # overlay: fixed → remediated only for simulated rows
  domain/remediation.py            # RemediationService: preview digest, branch-safe apply, audit outcomes
  services/remediation_reconcile.py  # NEW: reconcile + verification
  services/verification.py         # extract shared fresh_read() (spec 008 keeps behavior)
  services/audit.py                # outcome + check_id
  providers/base.py                # CorrectionPlan, PullRequestStatus, Protocol verbs
  providers/remediation_content.py # NEW: valid content per PR-tier check (#203)
  providers/github/adapter.py      # plan, branch reuse, PR status, settings read-back
  providers/gitea/adapter.py       # plan, branch reuse, PR status, contributing path
  providers/demo.py                # simulated plan / PR status
  persistence/{models,repositories,db}.py
  migrations/versions/c9f0d2e4a6b8_verified_remediation.py
  api/repos.py                     # preview, reconcile, merge alias, remediation object
  services/repo_detail.py          # structured remediation per check, drift, actions
frontend/src/components/RemediationControl.tsx, lib/api.ts, lib/api-types.ts (generated)
specs/001-fleet-control-plane/contracts/openapi.yaml
```

## Phases

0. Research → `research.md` (decisions D1–D10).
1. Design → `data-model.md`, `contracts/remediation-api.md`, `quickstart.md`.
2. Tasks → `tasks.md`.

## Risks

- Changing `fixed` semantics alters existing demo-only tests and the agent verify test that
  asserts `remediated` on a demo connection (kept: demo still simulates).
- Branch reuse rules depend on GitHub's compare API; covered with respx tests.
- The real-provider proof is owner-held (one follow-up issue).

## Analysis (speckit-analyze, auto-remediated)

- Coverage: FR-001→T008/T018 · FR-002→T008/T012 · FR-003→T016 · FR-004→T015/T016 · FR-005→T017 ·
  FR-006→T013/T014 · FR-007→T010/T011/T014 · FR-008→T010/T014 · FR-009→T006/T009 ·
  FR-010→T010/T019 · FR-011→T007/T013/T016 · FR-012→T017 · FR-013→T018 · FR-014→T016/T018 ·
  FR-015→T017/T020 · FR-016→T013/T023. No unmapped requirement.
- Gap remediated: reconciling a settings `applied` row (re-verify after the write) was in the
  data model but not in US1; T016/T019 now cover it (reconcile on `applied` skips the PR read
  and runs only the verification).
- Terminology aligned: "Check with provider" (UI) = reconcile (API) everywhere.
- Constitution: no violation found; no Complexity Tracking entry.
