# Tasks: Check applicability — score a repository only on the checks that fit it

**Input**: `specs/018-check-applicability/` (spec, plan, research, data-model, contracts/api-applicability.md, quickstart)

**Tests**: required — Constitution VII names check-evaluation, cross-connection isolation and the
conditional-request/304 path as mandatory suites, and Principle VIII behaviour does not ship
without tests. Every FR below is test-backed.

**Organization**: grouped by user story (spec.md). `[P]` = different files, no dependency on an
incomplete task.

## Phase 1: Setup

- [X] T001 Confirm the baseline is green on the branch before changes (`cd backend && ruff check src tests && ruff format --check && mypy && pytest -q`; `cd frontend && npm test && npm run lint && npm run build`) and record any pre-existing failures in the PR notes
  - Baseline at 73e63d1: backend 1634 passed, 1 skipped; ruff, format and mypy clean. Frontend 138 tests passed (21 files), lint and build clean. No pre-existing failures.

## Phase 2: Foundational (blocking — the vocabulary, the rule data, the storage, the contract)

- [X] T002 Add `RepoTrait`, `TRAITS`/`TraitInfo`, `TraitObservation`, `ApplicabilityRule`, `ApplicabilityDecision`, `ApplicabilitySource`, `Applicability`, `ApplicabilityOverride`; enum members `Determination.not_applicable`, `FindingStatus.not_applicable` (+ `status_for`), `UnknownReason.applicability_undetermined`, `UnmeasuredReason.none_applicable`, `ExclusionReason.not_applicable`, `BulkOutcome.not_applicable`, `VerificationStatus.not_applicable`; `Check.applies_when`; `Repo.traits` (`None` default) and `Repo.applicability_overrides`; `ScoreBreakdown.not_applicable`, `not_applicable_ids`, `applicability_overrides`, `preview_not_applicable` in `backend/src/hangar/domain/models.py` (data-model.md)
- [X] T003 [P] Declare the seven `applies_when` rules (exact `any_of` + `description` from data-model.md) in `backend/src/hangar/domain/checks/supply_chain.py` (`pinned_deps`, `lockfile`, `actions_pinned_sha`), `release.py` (`release_health`, `signed_releases`), `security.py` (`two_fa`, `dangerous_workflow`)
- [X] T004 [P] Add `RepoRow.traits` and `RepoRow.applicability_overrides` (JSON, nullable) with tolerant `to_domain` parsing (drop unknown trait keys / reason values; ignore override entries for non-catalog checks) in `backend/src/hangar/persistence/models.py`
- [X] T005 Write migration `backend/src/hangar/migrations/versions/<rev>_check_applicability.py` (`down_revision="e7f1a3c5b9d2"`): add both columns, no backfill; insert the upgrade announcement into `score_set_events` only when `policy` has a row (research R9); downgrade drops columns and deletes that event
- [X] T006 Update the OpenAPI contract `specs/001-fleet-control-plane/contracts/openapi.yaml` per `contracts/api-applicability.md` (enum deltas, new schemas, changed `ScoreBreakdown`/`RepoDetail`/`CatalogCheck`/scorecard/`AgentFinding`, four new paths, 409 on remediate/preview), then regenerate `frontend/src/lib/api-types.ts` with `npm run gen:api`

**Checkpoint**: models, rule data, columns, migration and contract exist; nothing reads them yet.

## Phase 3: User Story 1 — a score counts only the checks that fit (P1) 🎯 MVP

**Goal**: derived not-applicable decisions with evidence, excluded from numerator and denominator on every surface.
**Independent test**: quickstart §1–§3 (first half).

### Tests (write first; they fail until the implementation lands)

- [X] T007 [P] [US1] `backend/tests/unit/test_applicability.py`: `decide()` any-of yes/no; universal check; override wins over derived; exact v1 rule set pinned by check id; every `RepoTrait` has a `TRAITS` entry with label and description
- [X] T008 [P] [US1] Extend `backend/tests/unit/test_determinations.py`: not-applicable is never `verified_pass`/`remediated` even when the detector "passed" (vacuous) or an overlay says `fixed`/`pr_open`; `denominator = enabled − suppressed − not_applicable`; `not_applicable_ids` in catalog order; all-excluded repo → `none_applicable` (and `all_suppressed` when only suppressions); preview check that does not apply → `preview_not_applicable`, not `preview`/`preview_fail`
- [X] T009 [P] [US1] `backend/tests/integration/test_check_applicability.py` (GitHub, respx + `SyncService`): docs-only repo (no Dockerfile/workflows/manifest/release, user-owned) → the seven checks `not_applicable` with evidence naming the observed revision; a later sync after adding an unpinned `Dockerfile` → `pinned_deps` `fail`; org-owned repo with a release → `two_fa`/`signed_releases`/`release_health` evaluated as today; empty repository (409 head) → file-based facts `no`; same-named repos on two connections keep independent facts; a repo-body `304` carries `org_owned` forward from the stored snapshot and the tree/release facts are re-derived from the cached tree and the remembered `releases/latest` answer (Constitution VII 304-path suite; analyze remediation)
- [X] T010 [P] [US1] Same scenarios for Gitea in `backend/tests/integration/test_check_applicability.py` (Gitea section): `org_owned` undetermined with `unavailable`, `two_fa` keeps `unknown/unavailable`
- [X] T011 [P] [US1] Extend `backend/tests/integration/test_explainable_scores.py` and `frontend/tests/fixtures/explainable_scores.api.json` with not-applicable checks; Overview, Scorecard and Repo Detail equal the hand calculation (SC-002); the Scorecard's per-check `fail_count`, `not_applicable_count` and top-drift roll-up exclude not-applicable cells (FR-017; analyze remediation)
- [X] T012 [P] [US1] Assert zero new requests: run `backend/tests/integration/test_request_measurement.py` and `test_sync_request_budget.py` **without editing their locked numbers**; extend `test_tree_reads.py` to assert `package.json`/`pyproject.toml` are tracked paths (SC-004)

### Implementation

- [X] T013 [US1] Implement `backend/src/hangar/domain/applicability.py` (`decide(repo, check) -> Applicability`, evidence text from `TRAITS` + observation evidence; legacy `traits is None` → undetermined with "Awaiting re-evaluation on the next sync")
- [X] T014 [US1] In `backend/src/hangar/domain/policy.py`: `determination` per research R5 (suppressed → override → derived → overlay → detector); `CheckOutcome`; `breakdown_from`/`score_breakdown` per R6 (ids, counters, `none_applicable`, preview split); `evidence_for` for `not_applicable`
- [X] T015 [US1] GitHub facts in `backend/src/hangar/providers/github/detection.py`: add `package.json`, `pyproject.toml` to `_TREE_PATHS`; derive `has_dockerfile`, `has_workflows`, `package_manifest` from the tree index / reads `_files_group` and `_workflows_group` already make — `_Files.read_text` returns `None` for both absent and forbidden, so give the existing `Dockerfile` read a state-returning variant (present/absent/unknown) instead of calling `exists()` a second time, and add a non-probing `_Files.known_presence(path)` (tree index lookup, else the settled root listing, else `None`) for `package.json`/`pyproject.toml`/`Cargo.toml` so the head-less shape adds no probe (analyze remediation); `publishes_releases` from the `releases/latest` result; `org_owned` from the repo body `owner.type`, carried from `previous.traits` on a 304; set `Repo.traits`; rewrite the seven `OBSERVATIONS` entries to state the rule (no "→ pass" on absence)
- [X] T016 [P] [US1] Gitea facts in `backend/src/hangar/providers/gitea/detection.py` (same derivation; `org_owned` undetermined/`unavailable`; `OBSERVATIONS` texts)
- [X] T017 [US1] Persist facts in `backend/src/hangar/services/sync.py` upsert (replace `traits` on every observation; never write `applicability_overrides`); seed facts on demo snapshots in `backend/src/hangar/persistence/seed.py`
- [X] T018 [US1] Surface it: `backend/src/hangar/services/repo_detail.py` (per-check `applicability`, repo `traits`, `pass_count` display suffix), `backend/src/hangar/services/scorecard.py` (`not_applicable` cells excluded from `fail_count` and roll-up; `not_applicable_count` on `checks`/`preview_checks`), `backend/src/hangar/api/catalog.py` (`applies_when`, `not_applicable_count`, `override_count`; `pass_count` never counts not-applicable)
- [X] T019 [P] [US1] Frontend: `frontend/src/lib/status.ts` (`not_applicable` glyph `–`, label, neutral tone; `applicability_undetermined` reason label; `none_applicable` unmeasured label; tooltip part `K not applicable`) and `frontend/tests/unit/status.test.ts`
- [X] T020 [US1] Frontend: `frontend/src/components/ScorecardMatrix.tsx` cell glyph/tooltip; `frontend/src/screens/RepoDetail.tsx` not-applicable rows with evidence and source chip, and the *Repository facts* panel from `traits`; `frontend/src/screens/Catalog.tsx` *Applies to* line and counts; `frontend/tests/unit/applicability.test.tsx` (render cases) and update `explainable-scores.test.tsx`

**Checkpoint**: US1 independently demonstrable (quickstart §1–§3, §7 first half).

## Phase 4: User Story 2 — unreadable evidence never drops a check (P1)

**Goal**: undetermined facts keep the check applicable and `unknown`; legacy snapshots await evaluation.
**Independent test**: quickstart §2 (grant-withheld cases), §5.

- [X] T021 [P] [US2] Tests in `backend/tests/integration/test_check_applicability.py`: no file grant → file-based checks `unknown` (detector's `missing_permission` stands) and in the denominator; truncated tree without `Dockerfile` + forbidden direct read → `pinned_deps` `unknown/applicability_undetermined`, never a pass; forbidden `releases/latest` → `signed_releases`/`release_health` `unknown/applicability_undetermined`; head-less shape → `package_manifest` undetermined with no extra probe; SC-003: for each withheld grant, no repo's score is higher than with the grant
- [X] T022 [P] [US2] Unit tests in `backend/tests/unit/test_determinations.py`: undetermined + detector unknown keeps the detector reason; undetermined + detector fail/pass → `applicability_undetermined`; `traits is None` → breakdown `awaiting_evaluation`
- [X] T023 [US2] Implement the undetermined path and `awaiting_evaluation = evaluated is None or traits is None` in `backend/src/hangar/domain/policy.py`; evidence text for `applicability_undetermined` naming the fact and its reason
- [X] T024 [US2] Extend `backend/tests/integration/test_upgrade_from_release.py` and `test_container_migrations.py`: legacy rows read `awaiting_evaluation` until the next sync, no override exists, exactly one announcement event on an install with a policy and none on a fresh install, downgrade round-trips

**Checkpoint**: US1 + US2 = the honesty fix, shippable.

## Phase 5: User Story 3 — every decision is explainable (P2)

- [X] T025 [P] [US3] Render *Applies to* into `docs/checks.md` via `backend/src/hangar/providers/inventory.py` + `scripts/check_inventory.py`; run `python scripts/check_inventory.py render --write`; extend `backend/tests/unit/test_check_inventory.py`
- [X] T026 [P] [US3] Update `scripts/release/operator_rehearsal.py` `score_reconciles` to subtract not-applicable findings and cross-check `score.not_applicable`/`not_applicable_ids`/`applicability_overrides`; update `specs/017-go-no-go-rehearsal/contracts/operator-rehearsal.md` and `backend/tests/unit/test_operator_rehearsal.py`
- [X] T027 [US3] Frontend Repo Detail: per-check expandable rule + facts + source detail; breakdown line `N ÷ D scored · K not applicable`; tests in `frontend/tests/unit/applicability.test.tsx`

## Phase 6: User Story 4 — operator overrides with a reason (P2)

### Tests

- [X] T028 [P] [US4] `backend/tests/integration/test_applicability_overrides.py`: preview == apply result for two repos; blank/whitespace reason → 422; >500 repos → 422; unknown check → 404 `unknown_check`; unknown repo → 404; `applies` on a rule-less check → 422 `no_rule`; `not_applicable` on a rule-less check allowed; one `score_set_events` row per changed repo with the annotation; clear restores the derived decision without a sync and writes one event; clearing a repo with no override is a no-op; same-named repos on two connections independent; `rename_repos` keeps the override; repo deletion drops it; a sync never writes or drops it; the four paths are refused with an agent token (operator-only)
- [X] T029 [P] [US4] Unit tests for override precedence in `backend/tests/unit/test_determinations.py`: override `applies` where the fact is `no` → detector result with evidence naming the override; override `not_applicable` → excluded; suppression still wins; `ScoreBreakdown.applicability_overrides` names every overridden check in both directions (FR-012; analyze remediation)

### Implementation

- [X] T030 [US4] Extract the per-repo impact computation from `backend/src/hangar/services/catalog_acceptance.py` (`_repo_impact`, fleet figure) into a shared helper used by both acceptance and overrides (no behaviour change; `test_catalog_versions.py` stays green)
- [X] T031 [US4] `backend/src/hangar/persistence/repositories.py`: `set_applicability_overrides(session, connection_id, repo_id, check_id, override | None)` mirroring `set_repo_acceptance`
- [X] T032 [US4] `backend/src/hangar/services/applicability_overrides.py`: validate (check, reason 1–500 chars after strip, ≤500 repos, `no_rule`), `impact()` dry run, `apply()`/`clear()` writing overrides + one `score_set_events` row per changed repo (annotations per research R8)
- [X] T033 [US4] `backend/src/hangar/api/applicability.py` (four endpoints, `actor_dep`, `session_dep`, structured errors) and include it in `backend/src/hangar/api/__init__.py`
- [X] T034 [US4] Frontend: `frontend/src/lib/api.ts` calls; `frontend/src/components/ApplicabilityOverride.tsx` (single- and multi-repo modes, decision, required reason, impact preview table, confirm, clear; modelled on `CheckAcceptance.tsx`); wire the *Applicability* action into `RepoDetail.tsx` and *Overrides…* (multi-repo select) into `Catalog.tsx`; tests in `frontend/tests/unit/applicability.test.tsx` (reason required, preview shown before confirm, multi-repo request body, non-2xx → error toast)

**Checkpoint**: US4 demonstrable (quickstart §3, §7).

## Phase 7: User Story 5 — remediation and agents respect applicability (P3)

- [X] T035 [P] [US5] Tests: `backend/tests/integration/test_bulk_remediation.py` (plan excludes `not_applicable`), `test_bulk_execution.py` (target that stopped applying → skipped `not_applicable`), `test_remediation_pr_first.py` (remediate and remediation-preview → 409 `not_applicable`, no audit row, no provider call), `test_agent_findings.py` (`status: not_applicable` + guidance; fix-PR refused `not_fixable`), `test_agent_verify.py` / `test_verified_remediation.py` (verdict `not_applicable`; fresh snapshot carries stored overrides)
- [X] T036 [US5] `backend/src/hangar/services/fleet_remediation.py`: plan-time exclusion and execution-time outcome for `not_applicable` (before the generic not-failing branch)
- [X] T037 [US5] `backend/src/hangar/api/repos.py`: 409 `not_applicable` gate on remediate and remediation-preview before any provider call
- [X] T038 [US5] `backend/src/hangar/agent_contract.py` (agent `FindingStatus`/determination enums gain `not_applicable`, `AgentFinding.applicability`; the MCP tool output schemas derive from it — analyze remediation), `backend/src/hangar/services/agent_findings.py` (determination map + `_STATE_GUIDANCE[not_applicable]`), `agent_fix_pr.py` (refuse `not_fixable`), `verification.py` (`_VERDICT`), `remediation_reconcile.py` (status map); copy the stored `applicability_overrides` onto fresh snapshots in `verification.py` and `remediation_reconcile.py`; check `services/first_run.py` copy for the new status

## Phase 8: Polish & cross-cutting

- [X] T039 [P] Docs: `docs/scoring.md` § Applicability (facts table, rules table, precedence, undetermined, legacy snapshots, overrides, upgrade announcement; determination and unknown-reason tables gain rows; score formula updated); `docs/sync-cost.md` (0 new requests, two tracked tree paths); `docs/operator-guide.md` (overrides how-to); `docs/agent-mcp.md` (`not_applicable`); README § check catalog sentence and § `.hangar.json` contrast (no new `##` section); `CHANGELOG.md`
- [X] T040 [P] Ledger: add claim `CHECK-APPLICABILITY` (status `unverified`, mocked tests, missing proof per research R11) and touch `README-HONEST-UNKNOWN`, `README-HANGAR-JSON`, `SC-002` in `docs/release/ledger.toml`; `python scripts/release_ledger.py render --write && python scripts/release_ledger.py check`
- [X] T041 File follow-up GitHub issues (deferred work is tracked, never inline TODOs): (a) extend `lockfile` detection and the `package_manifest` fact to `go.sum`/`Gemfile.lock`/`composer.lock`/`Pipfile.lock`; (b) `ci_workflow_green` with no workflows is `unknown` though "not configured" is a fail; (c) owner decision on plan § Open questions 1–3; record the issue numbers here — filed (a) #274, (b) #275; (c) not filed: the owner accepted the defaults on 2026-12-22, recorded in plan § Open questions
  - Not filed by the implementing agent (instructed not to open issues); the three issue drafts were handed to the coordinator to file. Record the numbers here once filed.
- [X] T042 Full gate: `cd backend && ruff check src tests && ruff format --check && mypy && pytest -q`; `cd frontend && npm run gen:api && git diff --exit-code src/lib/api-types.ts && npm test && npm run lint && npm run build`; `python scripts/check_inventory.py check`; quickstart §1–§6

## Dependencies & execution order

- Phase 2 blocks everything. T002 → T003/T004 [P] → T005; T006 after T002 (enum names).
- US1 (T007–T020) needs Phase 2. Within US1: tests T007–T012 first; T013 → T014 → (T015, T016 [P]) → T017 → T018 → T019 [P] → T020.
- US2 (T021–T024) builds on T013–T015 (same functions); can run right after US1's T014/T015.
- US3 (T025–T027) needs US1's API fields.
- US4 (T028–T034) needs T014 (precedence) and T004 (column); T030 before T032.
- US5 (T035–T038) needs T014.
- Polish last; T042 is the final gate.

### Parallel opportunities

- T003 ‖ T004; T007 ‖ T008 ‖ T009 ‖ T010 ‖ T011 ‖ T012; T015 ‖ T016; T025 ‖ T026; T028 ‖ T029; T035 alongside US4 implementation; T039 ‖ T040.

## Implementation strategy

MVP = Phases 1–4 (US1 + US2): the honesty fix alone removes vacuous passes and unfixable fails and
never lets lost access raise a score. US3–US5 add explainability, the escape hatch and consistency.
