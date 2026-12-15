# Implementation Plan: Beta Release Qualification Plan & Evidence Ledger

**Branch**: `002-beta-release-qualification` | **Date**: 2026-12-15 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `/specs/002-beta-release-qualification/spec.md`

## Summary

Freeze what the Hangar public beta promises and make every promise traceable to proof. Deliver:

1. A **machine-checkable evidence ledger** at `docs/release/ledger.toml`. It holds:
   - the current release candidate and candidate history;
   - every claim (spec 001 SC-001–SC-010 and every README promise), each with owner, implementation pointers, existing tests, evidence items classified mocked/packaged/real-provider/inspection, status and follow-up;
   - the per-provider **support matrix**;
   - the **minimum-beta-scope decision**;
   - the **pending-change** reconciliation (#152 and the dependency-update backlog).
2. A **stdlib-only tool**, `scripts/release_ledger.py`, with three subcommands:
   - `check`: validate every FR-015 rule (see `contracts/ledger-schema.md`).
   - `render`: generate `docs/release/LEDGER.md`, a human-readable view grouped by status, plus the matrix and the decision.
   - `compare`: the credential-free candidate comparison (FR-001). It reads public GitHub release/tag data and anonymous GHCR manifests, then prints a TOML candidate block.
3. A **pytest suite**, `backend/tests/unit/test_release_ledger.py`. It runs `check` on the committed ledger, asserts that `LEDGER.md` equals `render` output, and proves that each check rule rejects a deliberately broken fixture. It runs in CI's existing `Backend` job, so a malformed ledger cannot merge (FR-015, SC-005).
4. **Procedure docs** at `docs/release/README.md`: comparing candidates, adding evidence, re-qualifying on a digest change, and sanitization (FR-017, FR-018).
5. **Initial population** from evidence observable today without credentials. This includes the candidate comparison: release v0.3.11, main `5ebdb649`, 55 commits ahead, and `latest`/`0.3`/`0` resolving to the 0.3.6 digest. Every gap links the later spec (02–13) that owns it. New issues are filed only for gaps no later spec owns, or for live user-facing defects (Clarifications Q4).

No product behavior changes. Nothing under `backend/src/hangar/` or `frontend/src/` is modified.

## Technical Context

**Language/Version**: Python 3.12+ (stdlib only: `tomllib`, `json`, `urllib`, `argparse`, `datetime`, `re`, `pathlib`)

**Primary Dependencies**: None new. The tool is standard library only. The test uses the existing `pytest` dev dependency.

**Storage**: Repository files. `docs/release/ledger.toml` is the source of truth and `docs/release/LEDGER.md` is the generated view. Git history is the evidence history.

**Testing**: `pytest` (`backend/tests/unit/test_release_ledger.py`), run by CI's `Backend` job (`ruff check .`, `mypy`, `pytest` from `backend/`).

**Target Platform**: Developer and CI machines (Linux/macOS). `compare` needs outbound HTTPS to `api.github.com` and `ghcr.io`. `check` and `render` are fully offline.

**Project Type**: Repository tooling and documentation alongside the existing web service (backend + frontend).

**Performance Goals**: `check` and `render` finish in well under 1 s. The test adds negligible time to the suite.

**Constraints**: Tests are hermetic, with no network in pytest. The ledger holds no secrets (FR-018). The tooling is not packaged into the product image, because the Dockerfile copies only `backend/src` and `frontend/`.

**Scale/Scope**: About 35–50 claims (10 SC, about 21 README promises, and the release-integrity claims), 5 provider paths, 10–20 matrix rows, 1 decision and about 3 pending-change records.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Assessment |
|---|---|
| I. Provider-Agnostic Core | **Pass.** No core or domain code is touched. Provider names appear only in docs and the ledger, which by definition describe provider paths. |
| II. Human-Triggered, PR-First Remediation | **Pass.** No remediation code is touched. The ledger *records* the "Mark merged" fabrication risk as a contradicted claim owned by spec 06. |
| III. Secure by Default, Fail Closed (non-waivable) | **Pass.** `compare` is anonymous and read-only. FR-018 forbids secrets in the ledger, and `check` rejects secret-shaped strings (L016). No security gate is weakened. |
| IV. Declarative, Data-Driven Checks | **Pass.** The catalog-count claim is recorded against the registry. The fix (generating the count) belongs to spec 05. |
| V. Homelab Simplicity (YAGNI) | **Pass.** Standard library only, with no new dependency: one script, one data file, one generated view. |
| VI. Observability, Resilience & Rate-Limit Discipline | **N/A** to runtime. `compare` makes a bounded handful of anonymous requests. |
| VII. Typed Contracts & Test Discipline | **Pass.** The ledger schema is a written contract. Each validator rule has a regression test, and the generated view is drift-checked, the same pattern as `gen:api`. |
| VIII. Honest State, No Fakes (non-waivable) | **Pass, and central to the design.** The schema forbids "verified" without dated evidence, a revision, and (for packaged or real-provider evidence) a digest. Entries start unverified. Failures are recorded as observed, never corrected. |

No violations, so Complexity Tracking is empty.

**Post-design re-check (after Phase 1)**: Unchanged; all gates pass. The design adds no runtime code path, no credential handling and no provider call from product code.

## Project Structure

### Documentation (this feature)

```text
specs/002-beta-release-qualification/
├── plan.md              # This file
├── research.md          # Phase 0 decisions R1–R8 + claim-inventory findings
├── data-model.md        # Phase 1 entities, fields, validation, state transitions
├── quickstart.md        # Phase 1 how to compare, add evidence, check, render
├── contracts/
│   ├── ledger-schema.md # TOML schema + check rules L001–L018
│   └── cli.md           # scripts/release_ledger.py subcommands, exit codes, output
├── checklists/requirements.md
└── tasks.md             # Phase 2 (/speckit-tasks)
```

### Source Code (repository root)

```text
docs/release/
├── README.md            # Procedure: candidate comparison, adding evidence, re-qualification, sanitization
├── ledger.toml          # SOURCE OF TRUTH
└── LEDGER.md            # GENERATED by `python scripts/release_ledger.py render --write`

scripts/
└── release_ledger.py    # stdlib-only: check | render [--write] | compare

backend/tests/unit/
└── test_release_ledger.py   # real-ledger check, view-sync check, one negative test per rule
```

**Structure Decision**: The release tooling sits at the repository root (`scripts/`, `docs/release/`) because it qualifies the whole product (image, docs, backend and frontend), not the backend package. It stays out of the product image, since the Dockerfile copies only `backend/src` and `frontend/`. The test lives in the backend suite only because that is the suite CI already runs on every PR. It loads the script by path with `importlib`, so the `hangar` package gains no dependency on release tooling. `mypy` is configured for the `hangar` package only, so the script is linted by `ruff` (the test imports it, and the script is also checked with `ruff check ../scripts`) and fully type-annotated for readers (research R6).

## Complexity Tracking

> No Constitution Check violations; nothing to justify.
