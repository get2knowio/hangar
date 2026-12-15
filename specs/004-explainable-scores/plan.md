# Implementation Plan: Explainable Scores

**Branch**: `004-explainable-scores` | **Date**: 2026-12-15 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/004-explainable-scores/spec.md`

## Summary

Make every hygiene figure honest and traceable. Provider snapshots now record which checks their detector **evaluated** and **why** each unknown is unknown, so nothing passes by omission (#204). One domain function turns a snapshot, the policy and the remediation overlay into per-check **determinations** and a **score breakdown** (numerator, denominator, coverage, measured state). Overview, Scorecard, Repo Detail and Catalog all read that single source, and the UI renders it.

Each adapter declares a per-check **observation** table as data. A script renders `docs/checks.md` from the catalog and those tables, and tests keep the inventory, the README count and the links tied to the registry. A hand-calculated fixture, shared by a backend API test and a frontend render test, proves the figures agree across surfaces before and after a sync refresh. The dependency graph (#110) is documented as an explicit blind spot.

## Technical Context

**Language/Version**: Python 3.13 (backend), TypeScript 5 / React 19 (frontend)

**Primary Dependencies**: FastAPI, Pydantic v2, SQLAlchemy async + Alembic, githubkit, respx (tests); React Query, vitest, openapi-typescript

**Storage**: SQLite by default. One additive Alembic migration adds two nullable JSON columns to `repos`.

**Testing**: pytest (serial), vitest; ruff, mypy, eslint, `tsc --noEmit`

**Target Platform**: The single Docker Compose stack (no change)

**Project Type**: Web application (backend + SPA)

**Performance Goals**: Scorecard stays one O(repos × checks) pass (Constitution VI). The breakdown is derived from the same determination matrix, never by re-scanning.

**Constraints**: Reads never hit the provider; there are no platform strings in domain or services; frontend types are generated.

**Scale/Scope**: 32 checks, 3 adapters (GitHub, Gitea, demo), 4 read surfaces.

## Constitution Check

| Principle | How this plan complies |
|---|---|
| I. Provider-agnostic core | Reasons and determinations are neutral enums in `domain/models.py`. The per-check observations and the "unavailable on this platform" decisions live in each adapter's `detection.py`. `providers/inventory.py` is the only place that enumerates adapters for the inventory; it imports adapter modules and does not touch `registry.py`, which spec 003 owns. |
| II. PR-first remediation | Unchanged. The remediation overlay is only *labelled* (`remediated` vs `verified_pass`). |
| III. Fail closed | Unchanged. No new env var weakens a gate. The golden-file regeneration is a test-module CLI, not an env var. |
| IV. Checks are data | `evidence_pass` is a data field on `Check`. Observations are data tables. A new catalog check with no detection shows `unknown`/`not_evaluated`, proven by test (SC-005). |
| V. Simplicity | No new service or dependency. One migration with two nullable columns. |
| VI. Resilience/efficiency | Determination matrix built once per request. Legacy rows degrade to `not_evaluated` without erroring. The 304 path carries `evaluated` forward for the metadata checks it reuses. |
| VII. Typed contracts | The OpenAPI contract gains `Determination`, `UnknownReason`, `UnmeasuredReason`, `ScoreBreakdown` and `CheckObservation`. Frontend types are regenerated with `npm run gen:api`, and the UI reads structured fields only. |
| VIII. Honest state | This is the purpose of the spec: no pass by omission, a reason per unknown, and no 100/0 for unmeasured scores. |

Gate result: **PASS**. Nothing goes in Complexity Tracking.

## Project Structure

### Documentation (this feature)

```text
specs/004-explainable-scores/
├── spec.md
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/api-scores.md
├── checklists/requirements.md
└── tasks.md
```

### Source Code (repository root)

```text
backend/src/hangar/
├── domain/models.py            # UnknownReason, Determination, UnmeasuredReason, ScoreBreakdown; Repo.evaluated/.unknown_reasons; Check.evidence_pass
├── domain/policy.py            # determination(), effective_status() via determination, score_breakdown(), fleet_compliance(), evidence_for() by reason
├── domain/checks/supply_chain.py  # dep_review relabel + evidence_pass
├── providers/base.py           # CheckObservation (neutral dataclass)
├── providers/inventory.py      # NEW: observations per provider, best action per provider
├── providers/github/detection.py  # evaluated + unknown reasons; OBSERVATIONS table
├── providers/gitea/detection.py   # evaluated + unknown reasons; OBSERVATIONS table
├── providers/demo.py           # carries snapshot as-is (no change in semantics)
├── providers/github/app_flow.py   # docstring count (one line)
├── persistence/models.py       # RepoRow.evaluated / unknown_reasons
├── persistence/seed.py         # demo fixtures declare evaluated + reasons
├── migrations/versions/c05e7a1b9d42_add_repo_evaluated_checks.py  # NEW
├── services/sync.py            # _upsert_repo copies the two fields (one hunk)
├── services/overview.py        # breakdown + nullable compliance
├── services/scorecard.py       # breakdown + nullable compliance
├── services/repo_detail.py     # determinations, breakdown, stale, catalog anchor
└── api/catalog.py              # observations per check
backend/tests/
├── fixtures/explainable_scores.json       # NEW hand-calculated fixture (input + expected)
├── fixtures/explainable_scores.json        # (golden API payload lives in frontend/tests/fixtures/)
├── unit/test_determinations.py            # NEW (#204, reasons, legacy, breakdown, unmeasured)
├── unit/test_check_inventory.py           # NEW (observations complete, docs/checks.md current, README count)
├── integration/test_explainable_scores.py # NEW fixture → every surface, before/after refresh
└── integration/test_hangar_json_resync.py # NEW suppression applied then lifted via the poller
scripts/check_inventory.py      # NEW render --write | check for docs/checks.md
docs/checks.md                  # NEW generated inventory
docs/scoring.md                 # NEW score model, trace, .hangar.json, blind spots
frontend/src/
├── lib/status.ts               # determination/reason labels, nullable score helpers
├── lib/api-types.ts            # regenerated
├── screens/{Overview,Scorecard,RepoDetail,Catalog}.tsx
└── components/{RepoTable,ScorecardMatrix}.tsx
frontend/tests/unit/explainable-scores.test.tsx  # NEW renders from the golden payload
specs/001-fleet-control-plane/contracts/openapi.yaml  # localized schema additions
README.md                       # lines 54, 77, 101, 191 only
docs/release/ledger.toml (+ LEDGER.md re-render)
```

**Structure Decision**: The existing web-app layout. All score math stays in `domain/policy.py`; services only assemble payloads.

## Phases

- **Phase 0 (research.md)**: the snapshot representation, the reason taxonomy, the treatment of legacy rows, the not-measured rule, the inventory location, #110, the fixture and golden mechanics, and the migration.
- **Phase 1 (data-model.md, contracts/api-scores.md, quickstart.md)**: entity fields and the API deltas.
- **Phase 2 (tasks.md)**: dependency-ordered tasks per user story.

## Cross-spec coordination

- **Migration** `c05e7a1b9d42` (down_revision `d9e0f1a2b3c4`, the actual current head (the brief named `f5a6b7c8d9e0`, but `a6b7c8d9e0f1`…`d9e0f1a2b3c4` follow it)). Whichever PR merges second re-points it.
- `services/sync.py` (`_upsert_repo`) is not in any listed lane. It gets a two-line hunk.
- `providers/github/app_flow.py`: a docstring count only.
- `openapi.yaml`: localized additions. The other runs may also edit it, so regenerate `api-types.ts` after merge.

## Complexity Tracking

None.
