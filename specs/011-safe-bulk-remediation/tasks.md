---
description: "Task list for spec 011: safe bulk remediation"
---

# Tasks: Safe Bulk Remediation

**Input**: `/specs/011-safe-bulk-remediation/` (plan.md, spec.md, research.md, data-model.md,
contracts/, quickstart.md)

**Tests**: Required (Constitution II and VIII behavior; every FR names its suite).

## Phase 1: Setup

- [ ] T001 Record the baseline (backend 1130 passed, 2 skipped; frontend 82 passed).
- [ ] T002 Add `bulk_writes` and `bulk_concurrency` to `backend/src/hangar/config.py`; document both in `deploy/.env.example` and the `CONTRIBUTING.md` configuration table.

## Phase 2: Foundational

- [ ] T003 Add `BulkRunStatus`, `BulkTargetState`, `ExclusionReason`, `BulkOutcome` to `backend/src/hangar/domain/models.py`.
- [ ] T004 Add `BulkRunRow`, `BulkTargetRow` to `backend/src/hangar/persistence/models.py`.
- [ ] T005 Add migration `backend/src/hangar/migrations/versions/b1c2d3e4f5a6_bulk_runs.py` (down `c9f0d2e4a6b8`, two empty tables); update `HEAD` in `backend/tests/integration/test_container_migrations.py`; confirm the pre-Alembic path creates the tables (`create_all`).
- [ ] T006 Create `backend/src/hangar/persistence/bulk_store.py`: create run/targets, load, counts (`GROUP BY`), claim target, record result, lease renew, mark interrupted, re-queue failed, cancel pending.
- [ ] T007 Redact spec 009 audit `result` text in `backend/src/hangar/domain/remediation.py` `_audit`, and add `redact_detail()` (secrets + URL userinfo, ≤240) to `backend/src/hangar/logging_redaction.py`.

## Phase 3: US1 — Plan (MVP)

- [ ] T008 [US1] Rewrite `backend/src/hangar/services/fleet_remediation.py` planning: eligibility (write kinds only, policy-enabled), enumeration by `connection_ids` / explicit targets (dedupe, cap 100), exclusions (D3), per-target spec 009 preview with bounded concurrency and quota floor, frozen summary + digest.
- [ ] T009 [US1] New router `backend/src/hangar/api/bulk.py` (`POST /checks/{check}/bulk-plans`, `GET /bulk-runs`, `GET /bulk-runs/{id}`); register in `backend/src/hangar/api/__init__.py`; remove `remediate-batch` from `backend/src/hangar/api/repos.py`.

## Phase 4: US2/US3 — Execute, cancel, restart, retry

- [ ] T010 [US2] Executor in `fleet_remediation.py`: one active run per process, per-connection serial workers under a `HANGAR_BULK_CONCURRENCY` semaphore, lease renewal, per-target revalidation (D4), spec 009 call with frozen digest, outcome mapping (D5), quota/rate-limit deferral (D6), timeout-retry audit row (D8), redacted detail.
- [ ] T011 [US3] Confirm / cancel / resume / retry operations with state checks, TTL, `HANGAR_BULK_WRITES` gate; interrupted detection on read (D7); cancel tasks on shutdown in `backend/src/hangar/main.py`.
- [ ] T012 [US2] API: `POST /bulk-runs/{id}/confirm|cancel|resume|retry` in `api/bulk.py`.

## Phase 5: Tests

- [ ] T013 [P] [US1] Rewrite `backend/tests/integration/test_bulk_remediation.py` (demo): plan lists included/excluded with reasons, not-eligible 422, confirm executes, idempotent second run, API state errors, `HANGAR_BULK_WRITES=false`, plan TTL, counts endpoint.
- [ ] T014 [P] [US2] `backend/tests/integration/test_bulk_mixed_batch.py`: the prompt's mixed batch through the API against live connections + respx `FakeGitHub` (duplicate `api` across connections, suppressed, read-only, existing PR, timeout after acceptance, revoked grant, newly failing repo after plan); assert zero out-of-scope writes, ≤1 PR per target after retry, redacted attributable results, counts = rows after restart and connection removal.
- [ ] T015 [P] [US3] `backend/tests/integration/test_bulk_execution.py` (stub providers): concurrency bound (per connection 1, global N), quota floor deferral, rate-limit deferral, cancel mid-run, interrupted → resume without duplicate PR, retry failed only, permission revoked locally, plan_changed, finding resolved, connection removed before resume, redaction of a secret in a provider error (bulk detail + audit row).
- [ ] T016 [P] Extend `backend/tests/integration/remediation_fakes.py`: refuse a second open PR for one head (422), timeout-after-accept switch, revoked (401) switch.
- [ ] T017 Update `backend/tests/integration/test_provider_isolation.py` and `test_demo_live_separation.py` bulk cases to the plan flow.

## Phase 6: US5/UI and contract

- [ ] T018 Update `specs/001-fleet-control-plane/contracts/openapi.yaml` (new paths + schemas, remove remediate-batch); `npm run gen:api`.
- [ ] T019 [US1] `frontend/src/components/BulkRemediation.tsx` + `frontend/src/lib/bulk.ts` (reason/outcome labels) + hooks in `frontend/src/lib/api.ts`; `ScorecardMatrix.tsx` opens it; `screens/Scorecard.tsx` lists recent runs.
- [ ] T020 [P] `frontend/tests/unit/bulk-remediation.test.tsx`: plan shows targets + exclusions with reasons, confirm posts, progress counts from server, retry only when failed > 0, writes-disabled notice.

## Phase 7: Polish

- [ ] T021 Docs: `docs/remediation-bulk.md` (flow, guarantees, bounds, fallback switch); `docs/sync-cost.md` bulk quota floor; `docs/operations/recovery-drill.md` wording.
- [ ] T022 Ledger: new claim `BULK-REMEDIATION` (hermetic evidence), keep "Bulk writes" `experimental` with updated `loses`; `release_ledger.py render --write` + `check`; `check_inventory.py check`.
- [ ] T023 File ONE owner-verification issue (real-provider mixed batch) and record its number here and in the ledger.
- [ ] T024 Point the CLAUDE.md SPECKIT block at this plan.
- [ ] T025 Gates: `ruff check . && mypy && pytest`; `ruff check ../scripts`; `ruff format --check` on new files; frontend `npm run lint && npm run build && npm test`.

## Dependencies

T002–T007 before T008; T008 before T010; T010–T012 before T013–T015; T018 before T019–T020.
