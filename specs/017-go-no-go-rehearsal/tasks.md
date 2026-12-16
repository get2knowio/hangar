# Tasks: Go/No-Go Rehearsal

**Input**: spec.md, plan.md, research.md, data-model.md, contracts/

Tests are required (Constitution VII; spec SC-003/SC-004): each rule lands with a unit test.

## Phase 1: Setup

- [X] T001 Create `specs/017-go-no-go-rehearsal/` artifacts and point CLAUDE.md's SPECKIT block at plan.md
- [X] T002 Verify baseline gates on the worktree (backend ruff/mypy/pytest, frontend lint/build/test) and record counts

## Phase 2: Foundational

- [X] T003 `scripts/release/go_no_go.py` skeleton: argparse subcommands, exit codes, git object helpers (`git rev-parse REV:path`, blob id of bytes), ledger loader (`tomllib`)

## Phase 3: User Story 1 — freeze and rehearse (P1)

- [X] T004 [US1] `freeze` subcommand (FR-001) in `scripts/release/go_no_go.py`
- [X] T005 [P] [US1] `scripts/release/operator_rehearsal.py`: Docker plumbing (network, Gitea, Hangar, cleanup, logs), Gitea provisioning, HTTP helper with forward-auth headers
- [X] T006 [US1] Operator steps `protected-access`, `scoped-sync`, `score-explanation`, `stale-data-recovery`, `reviewed-pr`, `verified-pass`, `audit-review`, `artifacts-secret-free` per contracts/operator-rehearsal.md, with pure assertion helpers (`score_reconciles`, `review_audit`, `pr_matches_preview`)
- [X] T007 [US1] Report writer (JSON + Markdown + step summary) with secret refusal
- [X] T008 [US1] `.github/workflows/go-no-go.yml`: platforms job, per-platform `rehearse` leg (build or pull, freeze, journey, operator, recovery, upload), `record` job; `contents: read`, no secrets
- [X] T009 [P] [US1] Unit tests `backend/tests/unit/test_operator_rehearsal.py` for the pure helpers and the step list; local run of the operator rehearsal steps against a real Gitea 1.24.6 + uvicorn (no Docker here) recorded in the PR

## Phase 4: User Story 2 — record and recommendation (P1)

- [X] T010 [US2] `record` subcommand: leg discovery, normalization, frozen-candidate binding, ten-step map, ledger risks, promises, owner-held items, optional paths, recommendation (FR-005, FR-006)
- [X] T011 [US2] `promises` subcommand (FR-007)
- [X] T012 [P] [US2] Unit tests in `backend/tests/unit/test_go_no_go.py`: each recommendation path, foreign report refused, missing leg, promises

## Phase 5: User Story 3 — decision record (P1)

- [X] T013 [US3] `docs/release/decision-record.template.toml` (FR-008)
- [X] T014 [US3] `check-decision` subcommand, rules D001–D015 (FR-009)
- [X] T015 [P] [US3] Unit tests: template valid and unapproved; each rule has a failing case

## Phase 6: User Story 4 — public verification (P1)

- [X] T016 [US4] `verify-public` subcommand reusing `promotion.Registry` (FR-010)
- [X] T017 [P] [US4] Unit tests with fake registry/fetcher: verified, wrong digest, missing platform, unpinned compose, changed guide, network error → 3; no write request made

## Phase 7: User Story 5 — runbook, coverage, triggers (P2)

- [X] T018 [US5] `docs/release/go-no-go.md` runbook (FR-011) incl. coverage and triggers; `docs/release/announcement-draft.md` (claim markers); `docs/release/tester-feedback.template.md`; rows in `docs/release/README.md`
- [X] T019 [P] [US5] Unit test: runbook names the four areas, two windows and four actions; links resolve (`scripts/check_links.py`)

## Phase 8: Polish & cross-cutting

- [X] T020 Ledger: append `GNG-REHEARSAL`, `GNG-DECISION-RECORD`, `GNG-PUBLIC-VERIFY`, `GNG-COVERAGE`, `GNG-PROMISES` (unverified; follow-up = owner issue); `render --write`, `check`, `check --view`
- [X] T021 File ONE owner issue (#251) (final-digest real-fleet rehearsal, testers, sign-off, promote/announce approvals, coverage assignees) and reference it from the ledger and runbook
- [X] T022 Adversarial review of the diff (honest state, fail-closed, secrets, publish-nothing); regression tests for any confirmed defect
- [X] T023 Full gates: backend ruff/mypy/pytest, `ruff check ../scripts`, `ruff format --check` on new files, ledger/inventory/link checks, frontend lint/build/test
- [ ] T024 Commit, push, open ONE PR, watch CI to green (do not merge); after a passing go/no-go run, record its packaged evidence on `GNG-REHEARSAL` (status stays `unverified`)

## Dependencies

T003 → T004, T010, T011, T014, T016. T005 → T006 → T007 → T008. T013 → T014. T018 before T019/T020.

## Analysis (speckit-analyze, auto-remediated)

- Contract `go-no-go-cli.md` named `record --frozen`; the design keeps one `frozen-inputs.json` per leg. Remediated: contract and quickstart use `record --reports DIR`, `freeze --platform`.
- FR-009 did not require tester feedback or filled public links for an approval; the decision-record contract gained D016/D017 and FR-009 was amended to match.
- Every FR maps to a task: FR-001 T004; FR-002 T005-T007; FR-003/FR-004 T008; FR-005/FR-006 T010; FR-007 T011; FR-008 T013; FR-009 T014; FR-010 T016; FR-011 T018; FR-012 T008/T012 (publish-nothing test); FR-013 T006 (`artifacts-secret-free`); FR-014 T020.
- No constitution conflict found (plan.md Constitution Check).
