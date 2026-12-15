# Implementation Plan: Verifiable Release Image

**Branch**: `005-verifiable-release-image` | **Date**: 2026-12-15 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `/specs/005-verifiable-release-image/spec.md`

## Summary

Turn a pushed version tag on a reviewed commit into one gated, signed, identifiable GHCR image set, and fix the alias race behind #202. Deliver:

1. **`release.yml` rewritten** as a build-once, gate-everything, promote-by-digest pipeline: `prepare` → (`checks` ∥ `build`) → (`scan` ∥ `smoke`, one leg per claimed platform on native hardware) → `decide` → `sign` → `verify-signature` (per platform) → `publish` (serialized, global concurrency group) → `verify-published` (per platform). Triggered only by `push: tags: v*`; `workflow_dispatch` is a non-publishing rehearsal with an optional injected gate failure.
2. **`ci.yml` made reusable** (`workflow_call`) so the release runs the exact PR checks. Backend installs from `uv.lock` with hash verification; `ruff check ../scripts` added; a frontend step fails when `npm run gen:api` changes `api-types.ts`.
3. **A new `image.yml` workflow** for pull requests and pushes to main: builds the image natively for each claimed platform (no push) and runs the same packaged smoke script against the local build.
4. **`deploy/Dockerfile` hardened**: digest-pinned bases and uv; SPA built on the build platform from `package-lock.json` (no unlocked fallback, no empty-dist fallback, entry page asserted); backend runtime deps installed from a hashed `uv export --locked` plus a no-deps wheel.
5. **Stdlib release tooling under `scripts/release/`**: `promotion.py` (tag classification, version consistency, the alias rule, registry read/retag/verify, the operator `known-good` and `realign` commands), `vuln_triage.py` (triage-file validation, scanner config), `release_record.py` (JSON + Markdown record), `smoke_image.sh` (the packaged smoke), and `deploy/platforms.json` (the single claimed-platform list).
6. **A packaged Playwright smoke** (`frontend/tests/packaged/smoke.spec.ts`) selected by `playwright.config.ts` when `HANGAR_SMOKE_BASE_URL` is set.
7. **Version sourcing**: `hangar.__version__` from package metadata; `FastAPI(version=__version__)` (one-line cross-spec touch in `main.py`).
8. **Hermetic tests** pinning the workflow structure, Dockerfile pins, the alias rule, triage validation, the record, contract consistency and version consistency.
9. **Docs and ledger**: `docs/release/image-verification.md` (verify, list, roll back, realign #202, rehearsal, assurances not provided); ledger claims updated and added; one owner-action issue for the real runs.

## Technical Context

**Language/Version**: Python 3.12+ stdlib for scripts (`argparse`, `json`, `tomllib`, `urllib`, `hashlib`, `re`); Bash for the smoke driver; TypeScript (Playwright) for the browser smoke; GitHub Actions YAML.

**Primary Dependencies**: No new product dependency. CI/release actions, all pinned by commit SHA: `astral-sh/setup-uv` v10.4.2, `sigstore/cosign-installer` v4.1.4, `actions/attest-build-provenance` v4.2.2, `anchore/scan-action` v7.4.3 (grype), `actions/upload-artifact` v7.0.2, `actions/download-artifact` v8.0.2, plus the docker/* and setup-node actions already in use. Image tool: `ghcr.io/astral-sh/uv:0.11.32@sha256:df4cae8f…`.

**Storage**: Repository files (`deploy/platforms.json`, `docs/release/vulnerability-triage.toml`, the ledger). The registry is the store for images, signatures and attestations; the GitHub Release carries the release record.

**Testing**: `pytest` (backend job) for all script logic and structure tests; `vitest` unchanged; Playwright packaged smoke run only by `smoke_image.sh` in Actions.

**Target Platform**: GitHub-hosted runners `ubuntu-24.04` (amd64) and `ubuntu-24.04-arm` (arm64); operator machines for verification.

**Project Type**: Release engineering for the existing web service.

**Performance Goals**: The release adds smoke legs of a few minutes each; PR image builds use the GHA cache.

**Constraints**: No Docker daemon or registry write here: nothing packaged runs locally; workflows are validated with `actionlint` + `shellcheck`, logic with hermetic tests. Every gate must block (no `continue-on-error`, no `always()` upstream of promotion). Least-privilege permissions per job.

**Scale/Scope**: 3 workflows touched/added, 1 Dockerfile, 4 scripts, 1 Playwright spec, ~6 test modules, 1 doc, ledger edits.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Assessment |
|---|---|
| I. Provider-Agnostic Core | **Pass.** No domain/service code changes. GHCR/GitHub strings live only in release tooling and docs, which are about the distribution channel, not a repo provider. |
| II. PR-First Remediation | **N/A.** No remediation code is touched. |
| III. Secure by Default, Fail Closed (non-waivable) | **Pass.** The smoke runs in documented `disabled` mode on loopback only. Registry writes use the workflow's `GITHUB_TOKEN`, scoped to the promotion jobs. Keyless signing avoids stored keys. The rehearsal's `inject_gate_failure` can only cause failure, never bypass a gate. No new env var weakens a gate. |
| IV. Declarative Checks | **N/A.** |
| V. Homelab Simplicity | **Pass.** No new runtime service or dependency. The image keeps one process. Scripts are stdlib only. |
| VI. Observability | **Pass.** The smoke exercises `/health`, migrations and restart. |
| VII. Typed Contracts & Tests | **Pass, strengthened.** A contract-consistency test and a generated-types drift step are added. Every new rule has a hermetic test. |
| VIII. Honest State (non-waivable) | **Pass, central.** Nothing is marked verified without a real run; the release record states assurances not provided; legacy images are never called known-good; the arm64 claim is withheld unless proven. |

Post-design re-check: unchanged (all Pass/N/A). One cross-spec touch (`main.py` version line), recorded below.

## Project Structure

### Documentation (this feature)

```text
specs/005-verifiable-release-image/
├── plan.md              # This file
├── research.md          # Decisions R1–R12
├── data-model.md        # Release tag, candidate, plan, record, triage entry
├── quickstart.md        # How to verify this spec locally and in Actions
├── contracts/
│   ├── release-pipeline.md   # Jobs, dependencies, permissions, invariants (tested)
│   ├── promotion-cli.md      # scripts/release/promotion.py interface + alias rule
│   └── release-record.md     # Record JSON schema + Markdown sections
├── checklists/requirements.md
└── tasks.md
```

### Source Code (repository root)

```text
.github/workflows/
├── ci.yml            # + workflow_call, uv.lock install, ruff ../scripts, gen:api drift step
├── image.yml         # NEW: PR/main native per-platform build + packaged smoke (no push)
└── release.yml       # REWRITTEN: prepare/checks/build/scan/smoke/decide/sign/verify/publish
deploy/
├── Dockerfile        # digest pins, locked installs, SPA assertion, build-platform stages
└── platforms.json    # NEW: the single claimed-platform list {platform, runner}
scripts/release/
├── promotion.py      # NEW: classify, check-versions, plan, publish, verify, known-good, realign
├── vuln_triage.py    # NEW: check, grype-config
├── release_record.py # NEW: build JSON + Markdown record
└── smoke_image.sh    # NEW: packaged smoke driver (pull, platform, migrate, health, UI, restart, upgrade)
frontend/
├── playwright.config.ts          # packaged mode when HANGAR_SMOKE_BASE_URL is set
└── tests/packaged/smoke.spec.ts  # NEW
backend/src/hangar/
├── __init__.py       # __version__ from package metadata
└── main.py           # FastAPI(version=__version__)   (cross-spec touch, spec 003's file)
backend/tests/unit/
├── test_release_promotion.py     # NEW
├── test_release_workflow.py      # NEW (workflow + Dockerfile structure)
├── test_vuln_triage.py           # NEW
├── test_release_record.py        # NEW
├── test_version_consistency.py   # NEW
└── test_contract_consistency.py  # NEW (runtime operations vs OpenAPI contract)
docs/release/
├── image-verification.md         # NEW
├── vulnerability-triage.toml     # NEW (empty triage set)
├── README.md                     # link to the new doc
├── ledger.toml / LEDGER.md       # claims updated/added, re-rendered
CLAUDE.md                          # SPECKIT pointer
```

**Structure Decision**: Release tooling stays outside the `hangar` package (spec 002 R6): it is not shipped in the image and is linted by `ruff check ../scripts`. Tests load scripts by path, as `test_release_ledger.py` does.

## Complexity Tracking

| Violation | Why Needed | Simpler Alternative Rejected Because |
|---|---|---|
| Cross-spec touch: `backend/src/hangar/main.py` (spec 003's file), version line + import | FR-003: the running image must report the release version | Leaving `0.1.0` makes the packaged version check impossible; the change is one import and one argument |
| Manifest retag implemented in Python against the registry API instead of `docker buildx imagetools create` | FR-012/FR-013 require the alias to be byte-identical to the promoted digest | `imagetools create` may re-serialize an index and change its digest; copying the exact manifest bytes cannot |
