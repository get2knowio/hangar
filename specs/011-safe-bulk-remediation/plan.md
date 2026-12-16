# Implementation Plan: Safe Bulk Remediation

**Branch**: `011-safe-bulk-remediation` | **Date**: 2026-12-16 | **Spec**: [spec.md](spec.md)

## Summary

Replace the one-shot, unplanned `POST /checks/{check}/remediate-batch` with a two-phase,
durable **bulk run**: plan (enumerate every connection-scoped target, preview each eligible one
through spec 009, record exclusions with reasons) → confirm (consent to that frozen plan) →
execute in the background with per-target revalidation, the frozen spec 009 `plan_digest`,
bounded concurrency and quota deferral → cancel / resume after restart / retry failed only.
History lives in two new tables whose rows are the only source of every displayed count.

## Technical Context

**Language/Version**: Python 3.12+ (FastAPI, SQLAlchemy async, githubkit, httpx); TypeScript
(React 18, TanStack Query, Vite, vitest).
**Storage**: SQLite (Postgres optional). One Alembic migration adding two NEW, empty tables
(`bulk_runs`, `bulk_targets`), based on `c9f0d2e4a6b8`.
**Testing**: pytest (TestClient, respx stateful GitHub fakes from spec 009, stub providers);
vitest.
**Constraints**: Planning and execution are explicit operator actions (they may read the
provider); page reads of a run never call the provider. One run executes per instance; one
target per connection at a time; `HANGAR_BULK_CONCURRENCY` connections in parallel (default 2).
**Scale**: ≤ 100 targets per run (the per-cycle repo cap's figure).

## Grounding — current code at `main` 2f41494

The prompt cites no file anchors. The seams it touches, verified at 2f41494:

| Seam | Location | Today |
|---|---|---|
| Bulk service | `backend/src/hangar/services/fleet_remediation.py:40-125` (`remediate_check_across`) | loops targets serially, calls `RemediationService.remediate` with **no `plan_digest`**; no plan, no persistence, no cancel/restart; read-only collapses to an audited deep-link |
| Bulk API | `backend/src/hangar/api/repos.py:287-335` (`remediate_batch`) | synchronous; results only in the response |
| Single-repo path | `backend/src/hangar/domain/remediation.py:146` (`preview`), `:194` (`remediate`, digest check, audited failures), `:111` (`_short`) | reused unchanged except audit-text redaction |
| Branch/PR reuse | `backend/src/hangar/providers/github/adapter.py:704` (`_resolve_branch`), `:946` (`_open_pr`) | open PR reused; existing branch reused; no ref update |
| Quota | `adapter.py:307` (`quota`), `services/sync.py:539` (`_quota_of`), `:553` (`_budget_stop`) | poller reserve `limit − round(limit × share)` |
| Overlay | `persistence/repositories.py:253` (`overlay_state`), `domain/policy.py:75` (`determination`) | current finding |
| Connection removal | `persistence/repositories.py:41` (`delete_connection`) | repos cascade; audit retained |
| Redaction | `backend/src/hangar/logging_redaction.py:47` (`redact_text`) | configured + decrypted secrets |
| UI | `frontend/src/components/ScorecardMatrix.tsx` (modal → `useRemediateBatch`) | count-only confirm |

## Constitution Check

| Principle | How this plan complies |
|---|---|
| I Provider-agnostic | Bulk is in `services/`; it talks to providers only through `RemediationService` and the `RepoProvider` seam (`quota` read via `getattr`, as sync does). Targets keyed by `(connection_id, repo_id)` everywhere; same-named repos never collide. No platform string added to services/domain. |
| II PR-first, human-triggered | Nothing runs without the operator's confirm of a frozen plan; resume and retry are explicit operator actions; every write goes through spec 009 (review branch + PR, never a push; idempotent; audited). |
| III Fail closed | Credentials attached before any provider call; isolation and missing credentials exclude/fail the target; the new settings only restrict (`HANGAR_BULK_WRITES=false`) or bound (`HANGAR_BULK_CONCURRENCY`); both documented. No new access surface — the endpoints sit behind the same access boundary as every `/api/v1` route. |
| IV Checks are data | No check changes; eligibility comes from the catalog tier. |
| V Simplicity | Two tables, one in-process executor, no queue service. |
| VI Resilience & rate limits | Per-target isolation; quota floor and rate-limit deferral; serial per connection; bounded parallelism; reads of a run never hit the provider. |
| VII Typed contracts | OpenAPI updated, frontend types regenerated; structured state/outcome/reason codes; counts computed server-side. |
| VIII Honest state | Outcomes come from what spec 009 returned; a timeout says the provider may have accepted it; counts derive from rows; nothing is marked done that was not done. |

Gate: PASS (no Complexity Tracking entries).

## Project Structure

```text
backend/src/hangar/
  domain/models.py                  # BulkRunStatus, BulkTargetState, BulkOutcome, ExclusionReason
  domain/remediation.py             # _audit: redact result text (one-line change)
  services/fleet_remediation.py     # REWRITTEN: plan, confirm, execute, cancel, resume, retry
  persistence/models.py             # BulkRunRow, BulkTargetRow
  persistence/bulk_store.py         # NEW: run/target queries, counts, lease
  migrations/versions/b1c2d3e4f5a6_bulk_runs.py   # NEW (down c9f0d2e4a6b8)
  api/bulk.py                       # NEW router: /checks/{check}/bulk-plans, /bulk-runs/...
  api/repos.py                      # remove remediate-batch
  config.py                         # bulk_writes, bulk_concurrency
  main.py                           # cancel executor tasks on shutdown
backend/tests/integration/test_bulk_remediation.py      # rewritten (demo)
backend/tests/integration/test_bulk_mixed_batch.py      # NEW: the mixed batch (respx GitHub)
backend/tests/integration/test_bulk_execution.py        # NEW: concurrency, quota, cancel, restart, retry
frontend/src/components/BulkRemediation.tsx             # NEW: plan → confirm → progress
frontend/src/components/ScorecardMatrix.tsx, screens/Scorecard.tsx, lib/api.ts, lib/bulk.ts
specs/001-fleet-control-plane/contracts/openapi.yaml
deploy/.env.example, CONTRIBUTING.md, docs/sync-cost.md, docs/remediation-bulk.md
docs/release/ledger.toml
```

## Phases

0. Research → `research.md` (decisions D1–D14).
1. Design → `data-model.md`, `contracts/bulk-api.md`, `quickstart.md`.
2. Tasks → `tasks.md`.

## Risks

- SQLite write contention between concurrent target sessions: writes are short single-row
  commits and parallelism is small (default 2).
- A background task in the request process: covered by the lease/interrupted design, and
  shutdown cancels tasks so a redeploy is the same as a crash.
- Removing `remediate-batch` breaks any external caller; it had no documented consumer beyond
  the SPA (agent tool #220 is not built).

## Analysis (speckit-analyze, auto-remediated)

- Coverage: FR-001→T008/T013/T014 · FR-002→T008/T013 · FR-003→T014 · FR-004→T010/T014/T015 ·
  FR-005→T010/T015 · FR-006→T010/T015 · FR-007→T011/T015 · FR-008→T011/T014/T015 ·
  FR-009→T010/T014 · FR-010→T006/T014 · FR-011→T007/T010/T014/T015 · FR-012→T009 ·
  FR-013→T002/T011/T013 · FR-014→T019/T020 · FR-015→T013. No unmapped requirement.
- Gap remediated: the spec's revalidation names `pr_already_open` when a Hangar PR became
  recorded open after planning (e.g. a crash after spec 009 recorded it), but research D5 had no
  row for it; added (succeeded, no provider call) so a resumed target is never written twice.
- Terminology aligned: "excluded" is a plan-time disposition; "skipped" is an execution-time
  terminal state with no write; both are counted separately.
- Constitution: no violation found; no Complexity Tracking entry.
