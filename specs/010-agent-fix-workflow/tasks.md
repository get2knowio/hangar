# Tasks: Agent fix workflow (spec 010)

**Input**: spec.md, plan.md, research.md, data-model.md, contracts/
**Tests**: required (Constitution VII; SC-003 — every mechanical rule has a test that fails without it).
Paths are relative to the repository root. `[P]` = parallelizable.

## Phase 1: Setup

- [X] T001 Create package `backend/src/hangar/agent_workflow/` (`__init__.py`, `__main__.py`) and add the `hangar-fix = "hangar.agent_workflow.cli:main"` console script to `backend/pyproject.toml`; confirm `uv lock --check` stays clean.
- [X] T002 [P] `models.py`: Run, Classification, FixDeclaration, ValidationResult, ReportRow, Report (pydantic) per data-model.md.
- [X] T003 [P] `state.py`: state-directory resolution (`--state-dir`, `HANGAR_FIX_STATE_DIR`, XDG, home) and refusal of a state directory inside the checkout.
- [X] T004 [P] `git.py`: argument-list git wrapper (no shell) with typed errors.

## Phase 2: Foundational

- [X] T005 `hangar.py`: call the merged tools through `hangar.mcp.server.call`; map `isError` to a typed `HangarError` (code, message, action, retry_after, candidates); record every tool name called.
- [X] T006 Unit tests in `backend/tests/unit/test_agent_workflow_rules.py`: the helper only ever calls the four read tools; no write tool name appears in the package (FR-018).

## Phase 3: US1 — assess honestly (P1)

- [X] T007 [US1] `resolve.py`: resolve each remote; stop on Hangar ambiguity, multiple repos, fork, no match (FR-004).
- [X] T008 [US1] `evidence.py`: every page of one evaluation (bounded restarts), revision comparison with the fetched remote head, one refresh via `hangar_verify_fix` when allowed (FR-005, FR-006).
- [X] T009 [US1] `classify.py`: the D6 table, `--covered`, review-branch trailers, visible sections (FR-009–FR-012).
- [X] T010 [US1] `report.py`: Markdown + JSON report, untrusted text quoted; `contracts/report.schema.json` generated from the model (FR-019).
- [X] T011 [US1] `cli.py` `start`, `report`; mode recorded.
- [X] T012 [P] [US1] Unit tests in `test_agent_workflow_rules.py` (pure rules with fake tool results).

## Phase 4: US2/US3 — patch and PR (P1/P2)

- [X] T013 [US2] `guards.py`: declaration validation (claimability, evidence paths, path safety, dependencies, cycles, ordering/grouping), diff guards (scope, `.hangar.json`, test deletion/shrink, silencing patterns, invented contacts) (FR-013, FR-014).
- [X] T014 [US2] `validate.py`: manifest discovery and run; check-specific validation (FR-015, FR-008).
- [X] T015 [US2] `publish.py`: worktree prepare, commit groups with trailers, publication gates, push without force, PR title/body from `pr_template.md`, export, record-pr, existing-work detection (FR-003, FR-016, FR-017).
- [X] T016 [US2] `cli.py`: `prepare`, `declare`, `commit`, `validate`, `publish`, `export`, `record-pr`, `cleanup` with mode checks (FR-001).
- [X] T017 [P] [US2] Unit tests in `test_agent_workflow_changes.py` (git in temp dirs; no Hangar).

## Phase 5: US5 — verify after merge (P2)

- [X] T018 [US5] `verify.py` + `cli.py verify`: ancestry gate, verify at merged head, bounded poll, re-list, persistent/new failures (FR-020).

## Phase 6: US6 — portable instructions (P3)

- [X] T019 [US6] `instructions.md` (single source) and `pr_template.md`; `cli.py instructions --client claude-code|codex [--install]` writes only to user configuration (FR-021).
- [X] T020 [P] [US6] Unit tests in `test_agent_workflow_changes.py`: install targets, refusal inside checkout, the instructions name every subcommand and rule.

## Phase 7: Hermetic end-to-end fixture

- [X] T021 `backend/tests/e2e_agent_workflow/fixture.py`: live Hangar, fixture provider over a bare remote, fixture forge, fixture repo builder, scripted agent.
- [X] T022 `test_mixed_repo.py`: one focused PR (two content fixes + CI repair beyond templates), maintainer handoff, unknown, suppression, existing Hangar PR, no unintended edits, injected command never run, no duplicate PR on rerun, write tools disabled (only read tools called; token has no write scope).
- [X] T023 `test_modes.py`: assessment-only changes nothing; patch mode exports and refuses publish; dirty checkout preserved; failed tests block the PR; no safe change → no PR.
- [X] T024 `test_remotes.py`: Hangar ambiguity across connections; two remotes; fork.
- [X] T025 `test_verify.py`: verified after merge; refused before merge; merged change still fails + newly introduced failure.

## Phase 8: Docs, ledger, polish

- [X] T026 `docs/agent-workflow.md` (setup, both clients × three modes, rules, threat model); link from `docs/agent-mcp.md`.
- [X] T027 CHANGELOG `[Unreleased]`; ledger claim `AGENT-FIX-WORKFLOW` (hermetic evidence) + render; CLAUDE.md SPECKIT pointer.
- [X] T028 File ONE owner-verification issue (real agent, real repo, both clients) linking #221.
- [X] T029 Gates: `ruff check .`, `ruff check ../scripts`, `ruff format --check` on new files, `mypy`, `pytest`; ledger/inventory checks; frontend gates unchanged.
