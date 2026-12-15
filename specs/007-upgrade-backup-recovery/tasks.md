# Tasks: Rehearsed Upgrade, Backup and Recovery

**Input**: Design documents from `/specs/007-upgrade-backup-recovery/`
**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/

**Tests**: Required (constitution VII; spec FR-017). `[P]` = parallelizable (different files).

## Phase 1: Setup

- [X] T001 Verify baseline gates on `ebe7da9`: backend `pytest` 664 passed, ledger `check`, inventory `check`
- [X] T002 Create `scripts/ops/` and `docs/operations/` directories

## Phase 2: Foundational — backup tool (blocks US1, US2, rehearsal)

- [X] T003 Implement `scripts/ops/hangar_backup.py` (`create`, `verify`, `restore`, `inspect`) per contracts/backup-tool.md
- [X] T004 [P] Unit tests `backend/tests/unit/test_backup_tool.py`: consistent online copy under a concurrent writer, manifest fields and no secret, refuse overwrite, checksum mismatch refused, restore refuses an existing target, `--replace` moves db + side files aside, inspect is read-only
- [X] T005 [P] Docker wrappers `scripts/ops/backup.sh`, `scripts/ops/restore.sh` (refuse a volume in use)

## Phase 3: User Story 2 + 3 — startup migration hardening (P1)

- [X] T006 `migrations/env.py`: explicit `BEGIN` on SQLite (isolation_level None + begin listener)
- [X] T007 `persistence/db.py`: migration engine with SQLite `BEGIN`; fresh and legacy paths in one transaction with `MigrationContext.stamp`; idempotent legacy `is_demo` backfill; orphan guard inside the transaction
- [X] T008 `persistence/db.py`: pre-migration SQLite backup (temp + rename, integrity check, refuse on failure)
- [X] T009 `persistence/db.py`: unknown/newer revision refusal; `DatabaseUnavailableError` for connect/classify failures (password hidden)
- [X] T010 `main.py`: log `startup.database_unavailable` / `startup.migration_failed` with action and re-raise; `startup.credentials_unreadable` after migrations
- [X] T011 Update `backend/tests/integration/test_container_migrations.py` (unchanged HEAD) + new cases: legacy failure mid-transaction leaves DB untouched (and backfill happens on retry), managed failure rolls back all revisions, newer revision refused, pre-migration backup written only when pending, unwritable backup dir refuses migration
- [X] T012 Generate `backend/tests/fixtures/v0_3_11_seeded.sql` with `scripts/ops/make_legacy_fixture.py` from the real v0.3.11 source (shared seeding module `scripts/ops/seeding.py`)
- [X] T013 `backend/tests/integration/test_upgrade_from_release.py`: fixture → app startup → head, counts preserved, demo/live labels, selection, suppressions, captured PRs, pending remediation, policy, audit; second upgrade from same fixture identical; restart no-op; backup → restore → identical
- [X] T014 `backend/tests/integration/test_startup_recovery.py`: unopenable path and locked DB → `DatabaseUnavailableError` + signal + no password; wrong key → app starts, signal, posture `unreadable-credentials`, 409 on a live action, nothing rewritten; right key restores

## Phase 4: User Story 5 — drill isolation (P2)

- [X] T015 `config.py`: `isolate_providers` strict bool (empty = unset; invalid refuses)
- [X] T016 New `backend/src/hangar/isolation.py`: `ProviderIsolatedError(CredentialMissingError)`, refused-route predicate, middleware
- [X] T017 `providers/registry.py` `provider_for` refuses live connections when isolated; `main.py` adds middleware, skips `sync.start()`, logs `startup.provider_isolation`
- [X] T018 `auth/posture.py` `provider-isolation` warning; OpenAPI `AccessWarning.code` enum; `npm run gen:api`
- [X] T019 `deploy/.env.example` + CONTRIBUTING configuration table row for `HANGAR_ISOLATE_PROVIDERS`
- [X] T020 `backend/tests/integration/test_provider_isolation.py`: every refusal (sync, remediate, merge, list repos, bulk, App flow, delete) with no adapter call; demo still works; posture warning; invalid value refuses; isolation does not relax access mode or key checks

## Phase 5: Rehearsal in CI (FR-015/016)

- [X] T021 `scripts/ops/rehearse.py` implementing all scenarios in contracts/rehearsal.md, using `seeding.py`, `backup.sh`, `restore.sh`
- [X] T022 `.github/workflows/image.yml` job `rehearsal` (matrix from platforms.json, read-only perms, cache-from only, v0.3.11 by digest, artifact upload)
- [X] T023 [P] Structure test in `backend/tests/unit/test_release_workflow.py` (or new) pinning the rehearsal job: previous image by digest, no write permissions, artifact upload `if: !cancelled()`

## Phase 6: User Story 6 + 1 + 4 — runbook (P1)

- [X] T024 `docs/operations/README.md`: inventory, key loss, when writes and sync must stop, Postgres note
- [X] T025 [P] `docs/operations/backup-restore.md`, `upgrade-rollback.md`, `recovery-drill.md`, `failure-signals.md` (signals, safe retries, measured timings from CI)
- [X] T026 Link the runbook from CONTRIBUTING (deployment section) — README untouched (spec 11 owns it)

## Phase 7: Polish & cross-cutting

- [X] T027 Ledger: add claims (OPS-BACKUP-RESTORE, OPS-UPGRADE, OPS-STARTUP-FAILSAFE, OPS-ROLLBACK, OPS-DRILL-ISOLATION), render, check
- [X] T028 File the owner-run replacement-host drill issue; reference it in claims and runbook
- [X] T029 CLAUDE.md SPECKIT pointer → this plan
- [X] T030 Full gates: ruff (src, tests, ../scripts), ruff format on new files, mypy, pytest; frontend lint/build/test; ledger + inventory checks
- [X] T031 Adversarial review of the diff; regression test per confirmed defect
- [X] T032 Push, open PR, watch CI; record the passing rehearsal run as packaged evidence and measured timings

## Dependencies

T003 → T004/T005/T012/T021. T006–T009 → T010 → T011/T013/T014. T015–T017 → T018–T020. T012 → T013. T021 → T022 → T032. Docs (T024–T026) after T021 so commands match; timings filled after T032.
