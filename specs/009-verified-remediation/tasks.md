---
description: "Task list for spec 009: verified remediation"
---

# Tasks: Verified Remediation

**Input**: `/specs/009-verified-remediation/` (plan.md, spec.md, research.md, data-model.md,
contracts/, quickstart.md)

**Tests**: Required (Constitution II and VIII behavior; every FR names its suite).

## Phase 1: Setup

- [X] T001 Record the baseline (backend 957 passed, 2 skipped; frontend 73 passed).
- [X] T002 Add the nullable columns to `RemediationRow` and `AuditRow` in `backend/src/hangar/persistence/models.py`.
- [X] T003 Add migration `backend/src/hangar/migrations/versions/c9f0d2e4a6b8_verified_remediation.py` (down `a1d5e7c3f9b2`; columns + legacy live `fixed` conversion + demo `simulated` backfill), mirror it on the pre-Alembic path in `persistence/db.py`, update `HEAD` in `backend/tests/integration/test_container_migrations.py`.

## Phase 2: Foundational

- [X] T004 Extend `RemediationState`, add `RemediationOutcome` values and `Remediation` fields in `backend/src/hangar/domain/models.py`; `AuditLogEntry` gains `check_id`, `outcome`.
- [X] T005 Add `CorrectionPlan`, `PullRequestStatus`, `SettingChange`, `ContentUnsafe`, `plan_digest()`; Protocol verbs `plan_correction` and `pull_request_status`; `CorrectionRequest.plan`; `CorrectionResult.readback/partial/branch` in `backend/src/hangar/providers/base.py`.
- [X] T006 Create `backend/src/hangar/providers/remediation_content.py`: valid content per PR-tier check and path, cooldown edits (Dependabot text insertion, Renovate JSON merge), unified diff.
- [X] T007 Persistence: `upsert_remediation` keeps unknown fields; overlay loaders ignore `fixed` on live connections; audit round-trips `check_id`/`outcome` in `backend/src/hangar/persistence/repositories.py`; `services/audit.py` accepts them.
- [X] T008 Policy overlay per research D1 in `backend/src/hangar/domain/policy.py` (+ evidence text for simulated fixes).

## Phase 3: US4 — Valid content (#203)

- [X] T009 [P] [US4] Unit tests `backend/tests/unit/test_remediation_content.py`: every generated file parses (YAML/JSON/front matter), GitHub and Gitea detectors pass it for the right reason, cooldown insertion keeps every line, unsafe configs refused.

## Phase 4: US2/US3 — Preview, consent binding, branch-safe apply

- [X] T010 [US2] GitHub adapter: `plan_correction`, `pull_request_status`, branch-reuse `_open_pr`, settings read-back in `backend/src/hangar/providers/github/adapter.py`.
- [X] T011 [US2] Gitea adapter: same verbs, `contributing` path, branch reuse in `backend/src/hangar/providers/gitea/adapter.py`.
- [X] T012 [US2] Demo provider: simulated plan and PR status in `backend/src/hangar/providers/demo.py`.
- [X] T013 [US2] `RemediationService`: preview, digest check (409 `plan_changed`), live idempotency through the adapter, `applied` for settings, audited failures and outcomes in `backend/src/hangar/domain/remediation.py`.
- [X] T014 [P] [US3] Tests `backend/tests/integration/test_remediation_branch_reuse.py` (respx GitHub + Gitea): open PR reused, closed PR branch reused without overwrite, spent branch replaced, no ref update/force/default-branch write, digest mismatch refused, preview content equals committed content.

## Phase 5: US1 — Reconcile and verify

- [X] T015 [US1] Extract `fresh_read()` in `backend/src/hangar/services/verification.py` (spec 008 behavior unchanged).
- [X] T016 [US1] Create `backend/src/hangar/services/remediation_reconcile.py` (lock, PR read, merge evidence, verification reuse/fresh read, audit per event, provider-down handling, demo simulation).
- [X] T017 [US1] API: preview, reconcile, merge alias, remediation object in `backend/src/hangar/api/repos.py`; `services/repo_detail.py` structured `remediation`, drift, action labels.
- [X] T018 [US1] Tests `backend/tests/integration/test_verified_remediation.py`: open / closed-unmerged / merged-failing / merged-passing / drift / provider-down / legacy merge alias / no pass from click, write success, merge evidence or read-back / audit actor+outcome / demo labelled simulated / read-only report + deep-link / isolation drill.

## Phase 6: US5 — Settings read-back

- [X] T019 [US5] Tests in `test_verified_remediation.py` + `test_remediation_pr_first.py`: security updates discloses alerts, both read back, partial completion audited, `applied` not a pass, verification after a fresh read.

## Phase 7: Contract + UI

- [X] T020 Update `specs/001-fleet-control-plane/contracts/openapi.yaml`; `npm run gen:api`.
- [X] T021 `frontend/src/lib/api.ts`: `useRemediationPreview`, `useReconcile`; `RemediationControl.tsx`: preview dialog with diff/settings/side effects and consent, reconcile button (live) vs "Mark merged (simulated)" (demo), merge/verification/drift display; bulk summary shows `applied`.
- [X] T022 [P] Frontend tests `frontend/tests/unit/remediation-control.test.tsx`: preview before consent sends the digest, live shows "Check with provider", demo labelled simulated, drift shown, non-2xx surfaces an error.

## Phase 8: Polish

- [X] T023 Update existing tests whose expectations encoded local success (`test_review_fixes.py`, `test_agent_verify.py`, `test_provider_isolation.py`, `test_bulk_remediation.py`) — demo keeps simulation; live now reconciles.
- [X] T024 Docs: README remediation lines that the acceptance requires, `docs/` remediation note, CHANGELOG `[Unreleased]`, CLAUDE.md SPECKIT pointer.
- [X] T025 Ledger: update `SC-008`, `README-PR-FIRST`, `README-REMEDIATION-VERIFIED` with mocked evidence; add `REMEDIATION-LIFECYCLE`; render + check; inventory check.
- [X] T026 File ONE follow-up issue for the real-provider proof on a disposable repository (owner accounts) and reference it from the ledger.
- [X] T027 Full gates: ruff, mypy, pytest; frontend lint/build/test; migration tests incl. `test_upgrade_from_release.py`.
