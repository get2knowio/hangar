---
description: "Task list for spec 004: explainable scores"
---

# Tasks: Explainable Scores

**Input**: Design documents from `/specs/004-explainable-scores/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/api-scores.md, quickstart.md

**Tests**: Required. Constitution VII requires check-evaluation tests and a regression test for every defect (#204, all-suppressed 100, empty fleet 0). FR-020 to FR-023 require named tests.

## Format: `[ID] [P?] [Story] Description`

---

## Phase 1: Setup

- [X] T001 Create `backend/tests/fixtures/` and record the baseline (backend 389 passed, frontend 44 passed) in the PR notes.

## Phase 2: Foundational (blocks all stories)

- [X] T002 Add `UnknownReason`, `Determination` and `UnmeasuredReason` enums, `ScoreBreakdown` model, `Repo.evaluated: list[str] | None = None`, `Repo.unknown_reasons: dict[str, UnknownReason]`, and `Check.evidence_pass: str = ""` in `backend/src/hangar/domain/models.py`.
- [X] T003 Add the `evaluated` and `unknown_reasons` nullable JSON columns to `RepoRow` and round-trip them in `to_domain` (`backend/src/hangar/persistence/models.py`). Copy both in `SyncService._upsert_repo` (`backend/src/hangar/services/sync.py`).
- [X] T004 Add the Alembic migration `backend/src/hangar/migrations/versions/c05e7a1b9d42_add_repo_evaluated_checks.py` (down_revision `d9e0f1a2b3c4`; batch-mode downgrade).
- [X] T005 Implement `determination()`, `effective_status()` (derived from it), `score_breakdown()`, `fleet_score()` and reason-aware `evidence_for()` in `backend/src/hangar/domain/policy.py`. Make `hygiene()` return `int | None` and `pass_count()` count `verified_pass + remediated`.

**Checkpoint**: Domain compiles; persistence round-trips the new fields.

## Phase 3: US1 — No pass by omission (P1) 🎯 MVP

- [X] T006 [US1] Write `backend/tests/unit/test_determinations.py`: a data-only check (not in `evaluated`) → `unknown`/`not_evaluated` and excluded from the numerator (#204 regression, SC-005); a legacy snapshot (`evaluated=None`) → `not_evaluated` with the "awaiting re-evaluation" evidence; reason-specific evidence (missing_permission only says "Insufficient scope"); fail beats unknown; suppression beats the overlay; `fixed` → `remediated` (status pass, not verified).
- [X] T007 [US1] GitHub detection: track `evaluated` per group and record an `UnknownReason` at every unknown site; carry `evaluated` and reasons for the metadata checks on the 304 path (`backend/src/hangar/providers/github/detection.py`).
- [X] T008 [US1] Gitea detection: `evaluated` per group; `_GITHUB_ONLY_UNKNOWN` → `unavailable`; `_UNIMPLEMENTED_UNKNOWN` → `not_evaluated` and excluded from `evaluated`; capability/403 → `missing_permission` (`backend/src/hangar/providers/gitea/detection.py`).
- [X] T009 [US1] Demo seed declares `evaluated` and `unknown_reasons` per fixture repo (`backend/src/hangar/persistence/seed.py`). Gitea platform gaps → `unavailable`; the unimplemented reads → `not_evaluated`; the others → `missing_permission`.
- [X] T010 [US1] Update existing tests that build `Repo(...)` directly and expect implicit passes: pass `evaluated=` explicitly via a shared helper. Extend the GitHub and Gitea interrogation tests to assert `evaluated` and the reasons (`backend/tests/**`).

## Phase 4: US2 — Numerator, denominator, coverage, not measured (P1)

- [X] T011 [US2] Services: `overview.py`, `scorecard.py` and `repo_detail.py` emit `score` breakdowns, nullable `hygiene_pct` and `compliance_pct`, `compliance_unmeasured_reason`, `measured_repo_count`, the per-check `determination`/`unknown_reason`, and `last_evaluated_at`. The scorecard keeps its single matrix pass.
- [X] T012 [US2] OpenAPI: add the schemas and fields of `contracts/api-scores.md` to `specs/001-fleet-control-plane/contracts/openapi.yaml`; run `npm run gen:api`.
- [X] T013 [US2] Regression tests in `test_determinations.py` and the contract tests: an all-suppressed repo → `null` / `all_suppressed` (not 100); an empty fleet → `null` / `no_repos` (not 0); all-unknown → `nothing_determined`; zero enabled → `no_enabled_checks`; the fleet mean excludes unmeasured repos. Update the existing tests that assert `int` compliance.
- [X] T014 [US2] Frontend `lib/status.ts`: `hygColor(null)` muted; `formatPct`; `determinationLabel`; `unknownReasonLabel`; `unmeasuredLabel`. Add unit tests in `frontend/tests/unit/status.test.ts`.
- [X] T015 [US2] Frontend screens: Overview `RepoTable` (null score → "not measured", breakdown tooltip); Scorecard header (mean of N measured; not-measured reason) and matrix row tooltip; RepoDetail header breakdown (numerator ÷ denominator, coverage, suppressed, unknown by reason, stale marker), per-finding determination label and catalog link `/catalog#check-<id>`; legend text.

## Phase 5: US3 — Inventory and registry-checked docs (P2)

- [X] T016 [P] [US3] Add `CheckObservation` to `backend/src/hangar/providers/base.py`. Add `OBSERVATIONS` tables for all 32 checks in the GitHub and Gitea `detection.py`.
- [X] T017 [US3] `backend/src/hangar/providers/inventory.py`: `observations_by_provider()` and `best_tier_label(check, provider_type)`. Expose `observations` per check from `backend/src/hangar/api/catalog.py`.
- [X] T018 [US3] `scripts/check_inventory.py` (`render [--write]`, `check`) generates `docs/checks.md` (summary counts, a per-check table, per-provider observation tables, a blind-spots section). Commit the rendered `docs/checks.md`.
- [X] T019 [US3] `backend/tests/unit/test_check_inventory.py`: every adapter table covers exactly the CATALOG keys; the `evaluated=False` observations match the adapter's non-evaluated IDs in an actual interrogation; `docs/checks.md` is current; the README and `app_flow.py` counts equal `len(CATALOG)`; one README table row per catalog label.
- [X] T020 [US3] Fix the README count lines (54, 77, 191) and the `app_flow.py:75` docstring; rename `test_catalog_has_exactly_31_checks` → `test_catalog_size_matches_registry_count`.
- [X] T021 [US3] Frontend Catalog: show the check ID, an anchor `id="check-<id>"`, and the per-provider observations (provider, observation, grant, fallback, best action).

## Phase 6: US4 — Dependency facts and the #110 blind spot (P2)

- [X] T022 [US4] Relabel `dep_review` to "Dependency review workflow present" with an `evidence_pass` stating that the dependency graph is not verified (`domain/checks/supply_chain.py`). Update the README row (line 101) and any test or e2e that matches the old label.
- [X] T023 [US4] Add the blind-spots section in the `docs/checks.md` generator (dependency graph, #110) and in `docs/scoring.md`. Add a unit test that `dep_review`'s pass evidence mentions the dependency graph.

## Phase 7: US5 — `.hangar.json` documentation and re-evaluation (P3)

- [X] T024 [US5] `backend/tests/integration/test_hangar_json_resync.py`: through `SyncService.sync_connection` with a respx-mocked GitHub API (implemented against the respx-mocked Gitea adapter, which shares the `.hangar.json` path through `HangarRepoConfig`), `.hangar.json` present → suppressed; the next sync with it removed (404) → scored again. Also cover malformed JSON and the reason fallback.
- [X] T025 [US5] Write `docs/scoring.md`: score model, determinations and reasons, staleness, not-measured, trace path, `.hangar.json` validation (accepted shapes, unknown IDs dropped, malformed ignored, reason display, needs read_files, applied on the next sync, re-scored on the sync after removal).

## Phase 8: Shared fixture (US2/SC-002)

- [X] T026 Write `backend/tests/fixtures/explainable_scores.json` (connections gh-acme, gh-labs, gitea-home; repos api×2, infra, sandbox, locked; remediations; `expected` per research.md hand calculation).
- [X] T027 Write `backend/tests/integration/test_explainable_scores.py`: seed with no demo data → assert Overview, Scorecard, Repo Detail and Catalog against `expected` and against each other → sync refresh through a fixture provider → assert again → compare against the golden `explainable_scores.api.json`. The `--write-golden` CLI regenerates it.
- [X] T028 Write `frontend/tests/unit/explainable-scores.test.tsx`: read the golden file and render Overview `RepoTable`, Scorecard and RepoDetail from it; assert the displayed scores, the "not measured" text, fleet 76% and the breakdown for `api` on gh-acme (26 ÷ 30, coverage 97%).

## Phase 9: Polish

- [X] T029 Ledger: update SC-002, SC-005, README-HONEST-UNKNOWN, README-CATALOG-COUNT, README-TIERS-DEGRADE and README-HANGAR-JSON (tests, implementation, missing_proof; status changes only with real evidence); add claims for spec 004 (EXPLAIN-*); then `render --write` and `check`.
- [X] T030 Point the CLAUDE.md SPECKIT block at `specs/004-explainable-scores/plan.md`.
- [X] T031 Run the gates: `ruff check . && mypy && pytest`; `ruff check ../scripts`; `ruff format --check` on touched files; frontend `npm run lint && npm run build && npm test`; `python scripts/release_ledger.py check`; `python scripts/check_inventory.py check`.
- [X] T032 File deferred-work issues (with the footer) for anything not done, e.g. real-provider evidence for reasons; record their numbers here. Filed: #212 (real-provider evidence for reasons, `.hangar.json` and the upgrade), #213 (Gitea Deep-link for unavailable checks), #214 (order-dependent token assertion in `test_github_live`). PR: #215.

## Dependencies & Execution Order

- Phase 2 blocks everything. US1 (T006–T010) precedes US2 because services read determinations.
- US3 T016 depends on T002 (`Capability` import only) and can proceed in parallel with US2.
- The fixture phase depends on US1 and US2 (fields) and T017 (catalog observations in the payload).
- Polish comes last.

## Analysis (speckit-analyze, auto-remediated)

- Coverage: every FR-001..FR-023 maps to at least one task (FR-001→T002/T003/T007–T009; FR-002/004/005→T005/T006; FR-003→T007–T009; FR-006/007→T005/T011; FR-008/009→T005/T011/T013; FR-010→T011/T027; FR-011/012→T015; FR-013→T016/T019; FR-014→T018/T019; FR-015→T017/T021; FR-016→T019/T020; FR-017→T025; FR-018→T022; FR-019→T023; FR-020→T024; FR-021→T026; FR-022→T027; FR-023→T028).
- Remediated: FR-013 originally listed the demo provider, which makes no reads; it is narrowed to the GitHub and Gitea adapters (spec amended). FR-006 placed `stale` on each finding, while data-model.md places it on the breakdown; spec amended to carry it on the breakdown and show it per finding.
- Constitution: no conflicts; Principle VIII is strengthened. No CRITICAL or HIGH findings remain.
