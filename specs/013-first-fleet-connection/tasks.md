---
description: "Tasks for spec 013 — First Fleet Connection"
---

# Tasks: First Fleet Connection

Implemented inline (no Agent tool in this run). `[P]` = parallelizable.

## Phase 1: Setup

- [X] T001 Verify baselines on 1e1858d (backend pytest, frontend vitest) and anchors in plan.md

## Phase 2: Foundational — provider seam

- [X] T002 Add `ProviderCredentialRejected` to `backend/src/hangar/providers/base.py` and `SyncReason.credential_rejected` to `domain/models.py`
- [X] T003 [P] New `providers/github/permissions.py`: per-check signal→permission table (App, fine-grained, classic, Gitea), `manifest_permissions(writable)`, `WRITE_GRANTS`
- [X] T004 [P] New `providers/qualification.py`: connection paths + `path_for(connection)`
- [X] T005 GitHub adapter: map 401 and a refused installation-token mint to `ProviderCredentialRejected`; App connections discover via `/installation/repositories` (D5, D8)
- [X] T006 Gitea client: 401 → `ProviderCredentialRejected` (D8)

## Phase 3: US1/US2 — one-click flow

- [X] T007 `app_flow.py`: `writable` default false; manifest from T003 (D1–D3)
- [X] T008 `app_flow.py`: optional `installation_id`/`state`; `request` → approval_pending; missing id → installation_incomplete; reconnect in place; state-less `update` → sync only (D7, FR-007–FR-009)
- [X] T009 `app_flow.py`: stop copying the GitHub selection into the allowlist (D5, FR-014)

## Phase 4: US3/US4 — selection, ids, rejection

- [X] T010 `services/connections.py`: unique ids with suffix (D6); `[]` = none (D4); `find_connection(base_url, owner)`; capability view helper
- [X] T011 `persistence/repositories.py`: deselection prune also drops remediation overlays (D9)
- [X] T012 `services/sync.py`: record `credential_rejected` with backoff
- [X] T013 `api/providers.py`: card fields (`selection`, `capabilities`, `unavailable_capabilities`, `connection_path`, `path_verified_live`), `connection_paths`, selection semantics

## Phase 5: Tests (regression for D1–D9)

- [X] T014 [P] `tests/unit/test_connection_permissions.py`: table covers all catalog checks; manifest read-only has no write; writable adds exactly the write grants; docs table matches code
- [X] T015 [P] `tests/integration/test_first_connection.py`: read-only default end to end; approval pending; incomplete; reconnect; state-less update; same owner on two hosts; installation discovery incl. newly granted repo; credential rejected (GitHub 401, token mint 404, Gitea 401) with no simulated data
- [X] T016 [P] Update `tests/integration/test_repo_allowlist.py` (none/subset/all, overlay drop, audit kept, 404 remediation after deselect, same-named repo isolation) and `test_github_app_flow.py` (selection not copied)

## Phase 6: Contract + UI

- [X] T017 OpenAPI: new fields/enum/params; `npm run gen:api`
- [X] T018 `Providers.tsx`: connect_status/connect_error copy, credential-rejected recovery, path label, unavailable capabilities, selection display
- [X] T019 `ConnectionModals.tsx`: one-click honors Writable; path qualification labels; picker "none"
- [X] T020 [P] vitest for T018/T019

## Phase 7: Docs, CI, ledger

- [X] T021 `docs/connecting.md` (walkthrough, callbacks, permissions by signal, write grants, lifecycle, qualification, owner procedure)
- [X] T022 `.github/workflows/gitea-live.yml` + `scripts/qualify/gitea_live.py` (real Gitea 1.24)
- [X] T023 Ledger: add CONNECT-* claims (SC-004 left as-is: the brief allows appending claims only; CONNECT-SELECTION traces SC-004); render + check; inventory check
- [X] T024 CHANGELOG [Unreleased]; CLAUDE.md SPECKIT pointer
- [X] T025 File the owner-evidence issue (real read-only run per advertised path)
- [X] T026 Full gates: ruff, mypy, pytest, ruff ../scripts, frontend lint/build/test

## Dependencies

T002 → T005/T006/T012; T003 → T007/T014; T004 → T013; T010 → T008/T013; T013 → T017 → T018/T019.
