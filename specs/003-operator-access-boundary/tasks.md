# Tasks: Operator Access Boundary and Stored-Credential Protection

**Input**: `specs/003-operator-access-boundary/` (spec.md, plan.md, research.md, data-model.md, contracts/)

**Tests**: required (Constitution VII: forward-auth mode resolution, fail-closed and header-trust
paths; every defect fixed lands with a regression test).

## Format: `[ID] [P?] [Story] Description`

## Phase 1: Setup

- [X] T001 Record the baseline: `pytest` (389 passed), `ruff check .`, `mypy`, frontend `npm run lint && npm run build && npm test`.

## Phase 2: Foundational (blocking)

- [X] T002 Add `HANGAR_SECRET_KEY_PREVIOUS` (`secret_key_previous`) and selector-source resolution (`access_mode_source`, empty-string-is-unset) to `backend/src/hangar/config.py`; drop the `effective_session_secret` fallback to `secret_key`.
- [X] T003 Key classification (`key_status`), MultiFernet decrypt, `CredentialUnreadableError`, `CredentialMissingError`, bounded redaction registry in `backend/src/hangar/persistence/crypto.py`.
- [X] T004 Migration `a7c3e9d1b2f4_add_connection_is_demo.py` (down_revision `d9e0f1a2b3c4`, the actual head — the brief named `f5a6b7c8d9e0`, which is mid-chain, backfill credential-less rows) + `ConnectionRow.is_demo` + `ProviderConnection.is_demo` + seed sets it.

## Phase 3: US1 — Refuse an unsafe or ambiguous start (P1)

- [X] T005 [US1] Test table `backend/tests/unit/test_startup_gate.py` covering G1–G24 of `contracts/startup-gate.md`.
- [X] T006 [US1] Implement G1–G24 in `validate_startup` (`config.py`); rewrite the unset-mode message to name `HANGAR_ACCESS_MODE`.
- [X] T007 [US1] Launcher `backend/src/hangar/__main__.py` binding `HANGAR_HOST:HANGAR_PORT`; unit test that it passes settings host/port to uvicorn.
- [X] T008 [US1] Update existing auth/OIDC tests whose fixtures relied on the removed fallbacks (no allowlist, no trust, session secret fallback).

## Phase 4: US2 — Only the intended operator enters (P1)

- [X] T009 [US2] Middleware: require session `exp`; re-check the session identity (`actor`/`sub`/`groups`) against the current allowlist each request (`auth/forward_auth.py`, `auth/oidc.py`); store `groups` at login and URL-encode the post-logout redirect (`auth/oidc_routes.py`).
- [X] T010 [US2] Hermetic acceptance `backend/tests/integration/test_access_acceptance.py`: forward-auth intended/second/forged/anonymous; protected `POST`/`PUT`/`DELETE` refused without identity; audit actor equals the identity; OIDC second identity denied at callback, expired/no-exp session 401, allowlist removal revokes.

## Phase 5: US3 — Usable key and demo/live separation (P1, closes #205)

- [X] T011 [US3] `add_connection` requires a credential; `provider_for` serves DemoProvider only for `is_demo` and raises `CredentialMissingError` otherwise (`services/connections.py`, `providers/registry.py`).
- [X] T012 [US3] `credential_status()` helper; card fields `demo`, `credential_status` (`api/providers.py`); global 409 handlers for crypto/credential errors (`main.py`); sync logs `sync.credential_unavailable` and skips safely (`services/sync.py`).
- [X] T013 [US3] Tests `backend/tests/integration/test_demo_live_separation.py`: #205 regression (POST without credential → 400), demo fixtures labeled and simulator-served, live missing/unreadable refuse remediation with 409, no key → 409 and nothing stored, database bytes contain no plaintext.
- [X] T014 [US3] Update existing tests that created credential-less connections.

## Phase 6: US4 — Replace and revoke (P2)

- [X] T015 [US4] Startup re-encryption `backend/src/hangar/persistence/rotation.py` over all five ciphertext columns; wired in `main.py` lifespan after migrations.
- [X] T016 [US4] `PUT /api/v1/providers/{id}/credential` (`api/providers.py`, `services/connections.py`): replace credential, replace/clear webhook secret; 400 for demo; 409 without key.
- [X] T017 [US4] Webhook receiver: unreadable per-connection secret → 503, no global fallback (`services/connections.py`, `main.py`).
- [X] T018 [US4] Tests `backend/tests/integration/test_credential_lifecycle.py` and `backend/tests/unit/test_crypto_keys.py`: rotation, previous-key decrypt, unreadable after rotation without previous, replace/clear, webhook 503, session-secret rotation invalidates a cookie.

## Phase 7: US5 — Posture and visibility (P2)

- [X] T019 [US5] `backend/src/hangar/auth/posture.py` (`build_posture`, ignored-settings table) + `GET /api/v1/access` (`api/system.py`); startup warnings include ignored settings.
- [X] T020 [US5] Redaction processor `backend/src/hangar/logging_redaction.py` wired in `main._configure_logging`; tests live in `backend/tests/unit/test_crypto_keys.py` (no separate `test_log_redaction.py`).
- [X] T021 [US5] Tests `backend/tests/integration/test_access_posture.py`: ignored lists per mode, key status, credential counts, no secret values.
- [X] T022 [US5] OpenAPI: `AccessPosture`, `CredentialUpdate`, `/access`, `/providers/{id}/credential`, card `demo`/`credential_status`; `npm run gen:api`.
- [X] T023 [US5] Frontend: `useAccess` in `frontend/src/lib/api.ts`; evaluation/posture banner `frontend/src/components/AccessNotice.tsx`, rendered under the Topbar in `frontend/src/app/App.tsx`; Providers screen banner shows the real posture; Add-connection warnings + submit disabled without key in `frontend/src/components/ConnectionModals.tsx`; demo badge; vitest coverage.

## Phase 8: US6 — Settings reach the container (P2)

- [X] T024 [US6] `deploy/docker-compose.example.yml` and `deploy/docker-compose.yml`: `env_file` delivery, explicit `HANGAR_ALLOW_PUBLIC_BIND=true` with comment, no CIDR default; `deploy/.env.example`: canonical selector, legacy commented, new rules documented, `HANGAR_SECRET_KEY_PREVIOUS`.
- [X] T025 [US6] `deploy/Dockerfile` (cross-spec touch): `ENV HANGAR_HOST=0.0.0.0`, `CMD ["python","-m","hangar"]`.
- [X] T026 [US6] Trace test `backend/tests/unit/test_settings_trace.py` (Settings ↔ `.env.example` ↔ CONTRIBUTING ↔ both Compose files); update `test_example_compose_forwarding.py`.
- [X] T027 [US6] CONTRIBUTING access-mode and configuration sections; CHANGELOG upgrade notes.

## Phase 9: Packaged acceptance and ledger

- [X] T028 `deploy/acceptance/run.sh` + `deploy/acceptance/README.md` (FR-025).
- [X] T029 Ledger: update owned claims (implementation anchors, tests, missing_proof, `README-CREDENTIAL-FAILCLOSED`/`README-COMPOSE-SETTINGS` status from mocked evidence, follow-ups) and add `ACCESS-POSTURE` and `CREDENTIAL-ROTATION` claims; `render --write`, `check`.
- [X] T030 File follow-up issues: upstream credential-revocation status (#210); packaged acceptance run, forward-auth script and OIDC procedure (#209).
- [X] T031 CLAUDE.md SPECKIT pointer → this plan; README only where a claim is now false.

## Phase 10: Polish

- [X] T032 Full gates: backend `ruff check . && mypy && pytest`, `ruff check ../scripts`, `ruff format --check` on touched files; frontend `npm run lint && npm run build && npm test`; `python scripts/release_ledger.py check`.

## Dependencies

T002–T004 before all stories. US1 before US2 (fixtures). US3 before US4. US5 needs T003, T012.
T022 before T023. T029 after all code.
