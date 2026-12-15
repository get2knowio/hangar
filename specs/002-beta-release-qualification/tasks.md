---
description: "Task list for spec 002 — beta release qualification plan & evidence ledger"
---

# Tasks: Beta Release Qualification Plan & Evidence Ledger

**Input**: Design documents from `/specs/002-beta-release-qualification/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/ledger-schema.md, contracts/cli.md, quickstart.md

**Tests**: Required. FR-015 and SC-005 demand an automated consistency check, and constitution VII requires a regression test for every rule.

**Organization**: Grouped by user story. Paths are repo-root relative. Run backend commands from `backend/` using the backend interpreter.

## Format: `[ID] [P?] [Story] Description`

---

## Phase 1: Setup

- [X] T001 Create directories `docs/release/` and `scripts/` at the repo root. Confirm that `deploy/Dockerfile` copies only `backend/src` and `frontend/` (plan Structure Decision), so neither directory reaches the image.
- [X] T002 [P] Create the `scripts/release_ledger.py` skeleton: a stdlib-only module docstring, `from __future__ import annotations`, an `argparse` entry point with subcommands `check`/`render`/`compare`, the `main(argv) -> int` signature, and an `if __name__ == "__main__": raise SystemExit(main())` guard (contracts/cli.md).

---

## Phase 2: Foundational (blocks all stories)

- [X] T003 Implement `load(path) -> dict` in `scripts/release_ledger.py`. It uses `tomllib`; on a parse error or missing file it raises a `LedgerLoadError` that is mapped to exit 2 with the message `L001 ledger: …` (contracts/cli.md, rule L001).
- [X] T004 Implement the `Finding` frozen dataclass (`code`, `subject`, `message`, `__str__`) and the enum constants in `scripts/release_ledger.py`. Constants: `STATUSES` (data-model.md Claim.status: verified/unverified/failed/contradicted), `EVIDENCE_CLASSES` (data-model.md Evidence Item.class: mocked/packaged/real-provider/inspection), `TEST_CLASSES` (data-model.md Existing Test.class), `ROLES` (data-model.md Claim.role), `PATHS`, `PERMISSIONS`, `ACCESS_MODES`, `DATABASES`, `ARCHES`, `CLASSIFICATIONS` (data-model.md Support-Matrix Row fields), `DECISION_STATUSES` (data-model.md Scope Decision.status) and `PENDING_STATES` (data-model.md Pending Change.state).
- [X] T005 Write the shared negative-test fixture builder `minimal_valid_ledger()` in `backend/tests/unit/test_release_ledger.py`. It returns a dict that passes every rule and is mutated per test. Load the script via `importlib.util.spec_from_file_location` from `Path(__file__).resolve().parents[3] / "scripts" / "release_ledger.py"`.

**Checkpoint**: The module loads, constants exist, and the fixture builder exists.

---

## Phase 3: User Story 4 — Reusable, validated ledger format (P2, but implemented first because US1–US3 and US5 populate it) 

**Goal**: `check` enforces L001–L018 and `render` produces a deterministic view.

**Independent test**: Each rule rejects a broken fixture, and the minimal fixture passes.

### Tests (write first, expect them to fail)

- [X] T006 [P] [US4] In `backend/tests/unit/test_release_ledger.py`, add `test_minimal_ledger_passes`, plus one parametrized negative test per rule L001–L016 and L018. Each test mutates `minimal_valid_ledger()` and asserts that exactly that rule's code appears in `check()` findings, with the offending subject id. Cases:
  - missing owner (L005)
  - verified without evidence (L006)
  - verified packaged without digest (L007)
  - unverified without follow_up, and a bad follow_up format (L008)
  - SC-007 untraced (L009)
  - matrix row naming an unknown claim (L010)
  - `supported` row backed only by a mocked claim (L011)
  - experimental row without `loses` (L012)
  - two adopted decisions, and a rule text lacking "blocked" (L013)
  - empty tests with empty missing_proof (L014)
  - a short SHA and a malformed digest (L015)
  - a `ghp_`-shaped string and a `-----BEGIN` string (L016)
  - candidate tag `matches_release` disagreeing with digest equality (L018)
  - invalid enum values for status, evidence class and arch (L003)
  - a duplicate claim id (L004)
  - a wrong field type (L002)
- [X] T007 [P] [US4] In the same file, add `test_render_is_deterministic` (render twice → identical; ends with `\n`; contains the GENERATED banner) and `test_view_drift_is_L017` (calling `check(doc, view_text=render(doc)+"x")` yields L017).

### Implementation

- [X] T008 [US4] Implement the structural rules L001–L004 and L015 in `scripts/release_ledger.py`: required top-level tables, field presence/type per contracts/ledger-schema.md, enums, duplicate ids across claims/decisions/candidates, SHA/digest formats. Each rule is a small function returning `list[Finding]`.
- [X] T009 [US4] Implement the claim rules L005–L009 and L014 (data-model.md Claim.owner, Claim.status, Claim.follow_up, Claim.revision, Claim.digest, Evidence Item.digest, Claim.missing_proof). L009 traces SC-001…SC-010 through `id` or `sc`.
- [X] T010 [US4] Implement the reference and classification rules L010–L013 (data-model.md Support-Matrix Row.classification and .loses, Scope Decision.gating, .status and .rule) and the candidate rule L018 (data-model.md Release Candidate.tags[].matches_release).
- [X] T011 [US4] Implement the secret scan L016, which recurses over every string value (FR-018).
- [X] T012 [US4] Implement `render(doc) -> str` per contracts/cli.md: section order, status-grouped "Needs attention" tables, a matrix grouped by path in fixed order, decisions, pending changes, candidate history, and full claim detail. Cell escaping and deterministic ordering are required. Implement L017 in `check()` when `view_text` is given.
- [X] T013 [US4] Wire the `check` and `render [--write]` subcommands with the exit codes 0/1/2 and the summary line from contracts/cli.md.
- [X] T014 [US4] Run `pytest tests/unit/test_release_ledger.py` from `backend/` until green. Run `ruff check . ../scripts` and `ruff format --check ../scripts tests/unit/test_release_ledger.py`.

**Checkpoint**: The validator and renderer are proven against fixtures.

---

## Phase 4: User Story 1 — Identify the release candidate (P1) 🎯 MVP

**Goal**: A credential-free comparison of release, registry and main, recorded in the ledger.

**Independent test**: `compare` reproduces the 2026-12-15 digests; the ledger `[candidate]` passes L018.

- [X] T015 [US1] Implement `compare` in `scripts/release_ledger.py` (contracts/cli.md, research R7): `urllib` only, anonymous GitHub REST plus an anonymous GHCR token, the index digest via HEAD, platforms and `platform_digests` via GET (excluding `unknown/unknown`), derived tags `latest`/major/major.minor/version, and TOML output to stdout. On failure, write `digest = "unresolved"` for that tag, or exit 3. `GITHUB_TOKEN` is never read.
- [X] T016 [P] [US1] Add `test_compare_builds_candidate_from_responses` to `backend/tests/unit/test_release_ledger.py`. It monkeypatches the module's HTTP fetch function with canned responses (no network) and asserts that the TOML output parses, `matches_release` is computed correctly for a mismatched `latest`, and an HTTP error yields `"unresolved"`.
- [X] T017 [US1] Run `python scripts/release_ledger.py compare` for real, and write `[candidate]` into `docs/release/ledger.toml` (data-model.md Release Candidate fields) with the observed values. Expected (research.md): release `v0.3.11`, main `5ebdb6492a7ac2906151cfc2458889e05f2990de`, 55 ahead, `latest`/`0`/`0.3` → `sha256:44449ec0…` (= 0.3.6), `0.3.11` → `sha256:fd57a43e…`, each with its `platform_digests`. Record whatever is actually observed, even if it differs.
- [X] T018 [US1] Add the release-integrity claims `REL-CANDIDATE` (the candidate is identified and reproducible) and `REL-TAGS` (moving tags resolve to the latest release; status `failed`, `inspection` evidence with the observed digests, follow_up `spec 08` plus the new issue from T019) to `docs/release/ledger.toml`.
- [X] T019 [US1] File a GitHub issue: "Moving image tags (latest, 0, 0.3) resolve to 0.3.6, not the latest release 0.3.11". Include the observed digests, the double trigger (`push: tags` + `release: published`), the race across the five releases published within 12 s, and a pointer to spec 08. Record the issue number in `REL-TAGS.follow_up`.

**Checkpoint**: The candidate is recorded and the mismatch is tracked.

---

## Phase 5: User Story 2 — Trace every launch claim (P1)

**Goal**: One claim for each of SC-001…SC-010 and for every distinct README promise, populated from research.md's claim map.

**Independent test**: `check` passes (L009 proves SC coverage), and every README section maps to at least one claim.

- [X] T020 [US2] Add claims `SC-001`…`SC-010` to `docs/release/ledger.toml`. Each needs journey, implementation, tests (with class, from research.md claim map), missing_proof, `status = "unverified"`, owner `@pofallon`, role, and follow_up mapped to the owning later spec:
  - SC-001 → spec 04
  - SC-002 → spec 05
  - SC-003 → spec 04
  - SC-004 → spec 03
  - SC-005 → spec 05
  - SC-006 → spec 10, spec 11
  - SC-007 → spec 02
  - SC-008 → spec 06
  - SC-009 → spec 04
  - SC-010 → spec 04
  Where research.md records a contradiction with existing artifacts, set `status = "contradicted"` with `inspection` evidence quoting it. Candidates: SC-005 (default-pass fallthrough), SC-006 (the README defers to CONTRIBUTING), SC-008 (placeholder PR content).
- [X] T021 [US2] Add the README claims to `docs/release/ledger.toml`, one per distinct testable statement (Clarifications Q3). Use ids `README-<TOPIC>`:
  - IMAGE-MULTIARCH, QUICKSTART, CACHED-READS, ETAG-QUOTA, CONNECTION-SCOPE, HONEST-UNKNOWN
  - CATALOG-COUNT, TIERS-DEGRADE, HANGAR-JSON
  - GITHUB-CONNECT, GITHUB-BYO, GITHUB-ENTERPRISE, GITEA
  - FAILCLOSED-STARTUP, WEBHOOK-HMAC, CREDENTIAL-FAILCLOSED, ACCESS-MODES
  - LEAST-PRIVILEGE, ENCRYPTION-AT-REST, PR-FIRST, LICENSE
  
  Also add `REMEDIATION-VERIFIED` (the "Mark merged" claim, spec 001 FR-016 honest state) and `COMPOSE-SETTINGS` (documented settings reach the container).
  
  Statuses:
  - `contradicted`, with quoted `inspection` evidence: CATALOG-COUNT (README 31 vs 32), GITEA ("designed-for" vs "first-class"), QUICKSTART ("no source checkout"), ETAG-QUOTA ("costs no API quota" vs unconditional sub-resource GETs), LICENSE (does not name AGPL-3.0), COMPOSE-SETTINGS (allowlists not forwarded), REMEDIATION-VERIFIED (local click → pass).
  - `unverified` for all others.
  
  Follow-ups:
  - IMAGE-MULTIARCH → spec 08
  - QUICKSTART → spec 10, spec 11
  - CACHED-READS, ETAG-QUOTA → spec 04
  - CONNECTION-SCOPE → spec 03, spec 07
  - HONEST-UNKNOWN, CATALOG-COUNT, TIERS-DEGRADE, HANGAR-JSON → spec 05, plus #110 where relevant
  - GITHUB-* → spec 03
  - GITEA → spec 03, spec 11
  - FAILCLOSED-STARTUP, CREDENTIAL-FAILCLOSED, ACCESS-MODES, ENCRYPTION-AT-REST, COMPOSE-SETTINGS → spec 02
  - LEAST-PRIVILEGE → spec 03
  - WEBHOOK-HMAC → spec 04
  - PR-FIRST, REMEDIATION-VERIFIED → spec 06, plus #62
  - LICENSE → spec 11
- [X] T022 [US2] File GitHub issues for the live user-facing defects that no later spec owns as a defect today (Clarifications Q4), and add each number to the matching claims' `follow_up`:
  - (a) Fix PRs write placeholder markdown into LICENSE, SECURITY.md, `.github/dependabot.yml`, `release-please-config.json` and `renovate.json`, producing invalid configs and a cooldown "pass" by substring match (claims SC-008, README-PR-FIRST).
  - (b) `effective_status` falls through to **pass** for any check an adapter never reports, so a data-only check fabricates a pass (SC-005, README-HONEST-UNKNOWN).
  - (c) A read-only connection with no credential is accepted and served by `DemoProvider`, so it looks like a healthy empty connection (README-CREDENTIAL-FAILCLOSED).
  - (d) The example Compose file drops documented security settings (OIDC/forward-auth allowlists, trusted-proxy secret); an empty allowlist admits every authenticated user (README-COMPOSE-SETTINGS, README-ACCESS-MODES).
  
  Each issue cites file:line from research.md and states "found by spec 002 qualification; owned for beta by spec NN".

**Checkpoint**: Every launch claim has a test pointer or "none", an owner, a status and a follow-up.

---

## Phase 6: User Story 3 — Support matrix per provider path (P1)

**Goal**: Separate matrix rows for github-app, github-pat, ghes, ghec-dr and gitea, each classified with what users lose.

**Independent test**: Each of the five paths has ≥1 row, no row is `supported` (no packaged or real-provider evidence exists yet, so L011 enforces this), and every row has `loses`.

- [X] T023 [US3] Add `[[matrix]]` rows to `docs/release/ledger.toml` (data-model.md Support-Matrix Row fields):
  - **github-app**: read-only and write × sqlite × forward-auth/oidc × amd64, classified `experimental` (implemented; mocked tests only); plus arm64 and postgres rows classified `experimental`.
  - **github-pat**: read-only and write, `experimental`.
  - **ghes**: `experimental` (URL derivation plus a mocked app-flow test only).
  - **ghec-dr**: `deferred` (no flow or detection test).
  - **gitea**: `experimental` (respx-only; no conditional requests; 50-repo cap).
  
  `provider_version = "untested"` where no real run exists. Every row references the relevant README-*/SC-* claims, and each `loses` states concretely what is unproven or degraded.

---

## Phase 7: User Story 5 — Minimum beta scope decision (P2)

**Goal**: A recorded, adopted decision with gating claims.

**Independent test**: `check` passes L010/L013, and every gating id resolves.

- [X] T024 [US5] Add `[[decision]]` `DEC-2026-12-15` to `docs/release/ledger.toml` (data-model.md Scope Decision fields):
  - `status = "adopted"`, `owner = "@pofallon"`, `ledger_revision` = the current candidate id.
  - `basis` = the "Hangar — Before We Announce" readiness review (2026-12-15).
  - `ratification = "merge of the PR introducing spec 002"` (Clarifications Q1).
  - `included`: self-hosted Docker Compose, SQLite, GitHub.com (App), read-only path, one proven authenticated deployment (forward-auth or OIDC), one real content fix via PR, single operator.
  - `excluded`, each with `loses`: Gitea (qualified independently: experimental), PAT (experimental), GHES (experimental), GHEC-DR (deferred), Postgres (experimental), arm64 (experimental until spec 08 proves it), bulk writes (experimental pending spec 07), managed hosting / multi-user roles / new providers / automatic fleet-wide changes (deferred).
  - `gating`: REL-TAGS, REL-CANDIDATE, SC-007, SC-008, SC-009, SC-010, README-REMEDIATION-VERIFIED, README-COMPOSE-SETTINGS, README-CREDENTIAL-FAILCLOSED, README-QUICKSTART, README-GITHUB-CONNECT, README-ACCESS-MODES, README-PR-FIRST, SC-002.
  - `rule` states that announcement is blocked while any gating claim is not verified, and that scope reduces only by a new dated decision. Set `beta_gating = true` on the gating claims.

---

## Phase 8: User Story 6 — Pending work reconciled (P3)

- [X] T025 [US6] Add `[[pending]]` entries to `docs/release/ledger.toml` (data-model.md Pending Change fields), each with an `affects` list and a `requalify` rule:
  - `#152`: open, observed 2026-12-15. Affects REL-CANDIDATE, README-IMAGE-MULTIARCH, REL-TAGS, plus CI/release-gate claims. Rule: versioning, CI and release-gate claims re-qualify on merge, and packaged evidence re-runs on the next digest.
  - `dependabot-backlog`: 30 open PRs #147–#201, including the Python 3.15 base image #201 and authlib #198. Affects README-IMAGE-MULTIARCH, README-ACCESS-MODES, REL-CANDIDATE. Rule: any merge moves the candidate revision, and packaged/real-provider evidence is bound to a digest.
  - `release-workflow`: the release.yml double trigger. Affects REL-TAGS.

---

## Phase 9: Polish & cross-cutting

- [X] T026 Write `docs/release/README.md`, covering:
  - the reviewer rule that `inspection` evidence may verify only artifact/document claims (analyze A4)
  - purpose
  - file roles (source vs generated)
  - candidate comparison procedure (scripted plus the manual curl fallback from quickstart.md)
  - evidence classes and what each can support (research R5)
  - adding/updating a claim from specs 02–13
  - the re-qualification rule on candidate change (FR-017)
  - the sanitization rules (FR-018)
  - status semantics
  - how the scope decision is changed
- [X] T027 Run `python scripts/release_ledger.py render --write` to generate `docs/release/LEDGER.md`.
- [X] T028 Add `test_committed_ledger_is_valid_and_view_in_sync` to `backend/tests/unit/test_release_ledger.py`. It loads the real `docs/release/ledger.toml`, asserts `check(doc, view_text=<LEDGER.md>) == []`, and asserts that every README `##`/`###` promise section named in research.md has ≥1 claim whose `source` cites it.
- [X] T029 [P] Add a "Release qualification" link to `docs/release/README.md` and `docs/release/LEDGER.md` in the README "Documentation" list. This is a docs link only; the README contradictions themselves are tracked to spec 11 and not fixed here.
- [X] T030 Run the full gates. Backend: `ruff check .`, `mypy`, `pytest`. Also `ruff check ../scripts` and `ruff format --check ../scripts`. Frontend: `npm run lint`, `npm run build`, `npm test` (unchanged, as a regression check). Record the results.
- [X] T031 Validate quickstart.md steps 1–4 by actually running them (`check`, `compare`, and a sample evidence edit reverted afterward).

---

## Dependencies & Execution Order

- Phase 1 → Phase 2 → Phase 3 (US4: validator/renderer) → Phases 4–8 (data population; US1 first, because the decision references the candidate id) → Phase 9.
- T017–T025 all edit `docs/release/ledger.toml`, so they run **sequentially**.
- T006/T007 [P] are written before T008–T013.
- T016 [P] is independent of T017.
- T019/T022 (issue filing) must precede finalizing the corresponding `follow_up` values.

## Parallel opportunities

- T002 can run alongside T001's verification.
- T006 and T007 are separate test functions; T016 is independent.
- T029 runs in parallel with T026.

## Implementation strategy

MVP = Phases 1–4: a validated ledger with the candidate recorded and the live tag mismatch tracked. Then populate claims (US2), the matrix (US3), the decision (US5) and pending changes (US6), and finish with docs and the full gates. No product code changes at any point.
