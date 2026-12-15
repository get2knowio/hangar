---
description: "Task list for spec 005 — verifiable release image"
---

# Tasks: Verifiable Release Image

**Input**: Design documents from `/specs/005-verifiable-release-image/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/

**Tests**: Required. The constitution (VII) requires a test for every rule, and FR-019 requires the pipeline structure to be pinned by a test.

## Format: `[ID] [P?] [Story] Description`

## Phase 1: Setup

- [X] T001 Create `scripts/release/` and `frontend/tests/packaged/`; add `deploy/platforms.json` listing `{platform: linux/amd64, runner: ubuntu-24.04}` and `{platform: linux/arm64, runner: ubuntu-24.04-arm}` (FR-008 single source)
- [X] T002 [P] Add `docs/release/vulnerability-triage.toml` (schema_version 1, no findings, header comment documenting fields and the 90-day rule)

## Phase 2: Foundational

- [X] T003 Implement `scripts/release/promotion.py` core: tag classification (both prerelease forms), PEP 440 normalization, version comparison, `compute_aliases`, `check-versions` (pyproject static/dynamic, package.json) per contracts/promotion-cli.md
- [X] T004 Implement registry helpers in `scripts/release/promotion.py`: injectable `fetch`, anonymous/authenticated GHCR token, tag listing with pagination, manifest GET (raw bytes, media type, digest), exact-bytes PUT retag, index platform digests (attestations excluded)
- [X] T005 Version sourcing: `backend/src/hangar/__init__.py` reads `importlib.metadata.version("hangar")`; `backend/src/hangar/main.py` passes `version=__version__` (cross-spec touch, version line + import only)
- [X] T006 [P] Test `backend/tests/unit/test_version_consistency.py`: app version == `hangar.__version__` == pyproject version == frontend package.json version (regression for `0.1.0`)

## Phase 3: User Story 1 — one gated, identifiable image set (P1)

- [X] T007 [US1] Make `.github/workflows/ci.yml` reusable (`workflow_call`), concurrency `ci-${{ github.workflow }}-${{ github.ref }}`, keep job names `Backend`/`Frontend`
- [X] T008 [US1] Rewrite `.github/workflows/release.yml` per contracts/release-pipeline.md: `prepare` (classify, main reachability, check-versions, platforms), `checks` (reusable CI), `build` (one multi-platform build, candidate tag, SBOM + provenance, OCI labels, digest + platform digests outputs)
- [X] T009 [US1] Add `decide` job: `promotion.py plan` (anonymous), step summary, fail on `conflict`
- [X] T010 [P] [US1] Test `backend/tests/unit/test_release_promotion.py`: classify valid/invalid tags, normalize, check-versions (match, mismatch, dynamic), index platform parsing

## Phase 4: User Story 2 — moving tags follow the newest release (#202) (P1)

- [X] T011 [US2] Implement `plan`/`publish`/`verify`/`realign` commands in `scripts/release/promotion.py` (version tag create/noop/conflict; re-plan after the version write; alias writes only when digests differ)
- [X] T012 [US2] Add `publish` job to `release.yml`: `if: github.event_name == 'push'`, job-level `concurrency: ghcr-promotion` (no cancel), `promotion.py publish` with `GITHUB_TOKEN`, `promotion.py verify`
- [X] T013 [P] [US2] Tests in `test_release_promotion.py`: alias scenarios (out-of-order, burst, retry, prerelease, new major then older patch, stale legacy `0.3`), version-tag immutability (noop/conflict), exact-bytes retag via a fake registry, verify mismatch, realign dry-run makes no writes

## Phase 5: User Story 3 — a failed gate prevents promotion (P1)

- [X] T014 [US3] Add `workflow_dispatch` rehearsal input `inject_gate_failure` and the injected-failure step in `smoke` (dispatch only)
- [X] T015 [P] [US3] Test `backend/tests/unit/test_release_workflow.py`: triggers, no ref-keyed workflow concurrency, `publish` transitively needs every gate, no `continue-on-error`/`always()`/`failure()`/`cancelled()` upstream of publish, push-only `if` on sign/publish, least-privilege permissions, SHA-pinned `uses:` in all workflows, no platform literals in workflows, `ci.yml` is callable with `Backend`/`Frontend` names

## Phase 6: User Story 4 — packaged smoke on every claimed architecture (P1)

- [X] T016 [US4] Write `scripts/release/smoke_image.sh`: anonymous pull (empty DOCKER_CONFIG), image/host platform match, optional previous-release volume init, fresh start, migration heads check, `/health`, `/openapi.json` version, Playwright UI, policy write, restart and re-check, cleanup trap, `smoke-result.json`
- [X] T017 [P] [US4] Update `frontend/playwright.config.ts` (packaged mode when `HANGAR_SMOKE_BASE_URL` is set: `testDir ./tests/packaged`, no webServer) and add `frontend/tests/packaged/smoke.spec.ts` (app shell + version, catalog loads from the API, no failed same-origin requests); add `smoke:packaged` npm script
- [X] T018 [US4] Add `smoke` matrix job to `release.yml` (native runner per platform, contents: read only, `docker logout`, previous = current `latest` digest)
- [X] T019 [US4] Add `.github/workflows/image.yml` (PR + push to main): per-platform native build with `load: true`, same smoke script with `--no-pull`, artifacts uploaded

## Phase 7: User Story 5 — verify and find the previous known-good (P2)

- [X] T020 [US5] Add `sign` and `verify-signature` jobs to `release.yml` (cosign keyless, attest-build-provenance push-to-registry, exact-identity verify on each platform runner) and `verify-published` matrix
- [X] T021 [US5] Implement `scripts/release/release_record.py` (JSON + Markdown per contracts/release-record.md, validation) and wire it into `publish` (artifact + GitHub Release create with `--verify-tag`, prerelease flag, or asset upload if the Release exists)
- [X] T022 [US5] Implement `known-good` in `scripts/release/promotion.py` (GitHub Releases with a `release-record.json` asset vs registry digests; legacy marking)
- [X] T023 [P] [US5] Tests `backend/tests/unit/test_release_record.py` (fields, validation failures, verification commands carry exact identity, Markdown sections) and known-good cases in `test_release_promotion.py`
- [X] T024 [US5] Write `docs/release/image-verification.md` (verify signature/provenance/SBOM, list versions, previous known-good, roll back by digest, #202 realign owner step, rehearsal, retries, assurances not provided) and link it from `docs/release/README.md`

## Phase 8: User Story 6 — locked inputs (P2)

- [X] T025 [US6] Harden `deploy/Dockerfile`: digest-pinned `node`, `python`, `uv`; `--platform=$BUILDPLATFORM` SPA and backend-deps stages; `npm ci` from explicit lockfile; assert `dist/index.html`; `uv export --locked` + `uv build --wheel`; runtime `pip install --require-hashes` + `--no-deps` wheel
- [X] T026 [US6] CI backend install from the lock (`setup-uv`, `uv export --locked --all-extras`, `pip install --require-hashes`, `pip install --no-deps -e .`), `ruff check ../scripts`; frontend `gen:api` drift step
- [X] T027 [P] [US6] Dockerfile assertions in `test_release_workflow.py` (every external FROM/COPY --from digest-pinned, `npm ci`, no `npm install`, no empty-dist fallback, `--require-hashes`, `uv export --locked`)
- [X] T028 [P] [US6] Test `backend/tests/unit/test_contract_consistency.py` (contract ⊆ app routes; app ⊆ contract ∪ exceptions; exception list is exactly the reasoned three)

## Phase 9: User Story 7 — assurances and the vulnerability gate (P3 + FR-010)

- [X] T029 [US7] Implement `scripts/release/vuln_triage.py` (`check`, `grype-config`) and the `scan` matrix job in `release.yml` (render config, anchore/scan-action high/only-fixed/fail-build, JSON report artifact, counts output)
- [X] T030 [P] [US7] Test `backend/tests/unit/test_vuln_triage.py` (valid file, missing fields, expiry > 90 days, expired entry reported and not ignored, config rendering)

## Phase 10: Polish & cross-cutting

- [X] T031 Ledger: update REL-TAGS, REL-CANDIDATE, README-IMAGE-MULTIARCH (implementation, tests, missing proof, owner steps); add REL-PROMOTION-RULE, REL-GATE-BLOCKS, REL-SBOM, REL-PROVENANCE, REL-SIGNATURE, REL-LOCKED-INPUTS, REL-PACKAGED-SMOKE, REL-KNOWN-GOOD, REL-VULN-TRIAGE; update `[[pending]]` #152 and release-workflow entries; `render --write` and `check`
- [X] T032 File one owner-action issue for the real runs (rehearsals, first release, per-arch smoke, signature verification, #202 realign) and reference it as the follow-up of the new/updated claims
- [ ] T033 Run gates: backend `ruff check . && ruff check ../scripts && mypy && pytest`, `ruff format --check` on touched files, frontend `npm run lint && npm run build && npm test`, `actionlint`, `shellcheck`, `release_ledger.py check`
- [ ] T034 Record in the PR: cross-spec touch (`main.py`), #152 conflict points, unverified items with owner steps, no `make ci` exists

## Dependencies & Execution Order

- T003–T004 before every promotion command and test; T005 before T006.
- T007 before T008 (`checks` calls ci.yml). T008 before T009, T012, T014, T018, T020, T029 (same file, sequential).
- T016–T017 before T018–T019.
- T021 before wiring the record into `publish` (T021 includes the wiring).
- T031 after all tests exist (claims cite them); T032 before T031's follow-up references are final.
- [P] tasks touch distinct files and can run in parallel.
