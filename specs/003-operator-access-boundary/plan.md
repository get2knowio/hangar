# Implementation Plan: Operator Access Boundary and Stored-Credential Protection

**Branch**: `003-operator-access-boundary` | **Date**: 2026-12-15 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/003-operator-access-boundary/spec.md`

## Summary

Make the boundary between an evaluation instance (`disabled`, loopback) and a networked
instance (`forward-auth` / `oidc`) explicit and fail-closed, and make stored secrets safe to
hold. The startup gate (`config.validate_startup`) gains selector-ambiguity, allowlist,
proxy-trust, session-secret, redirect-URL and key-usability rules; a launcher makes the bind
gate read the real bind. The middleware re-checks OIDC sessions every request. Crypto gains
key classification, a previous key for rotation, a startup re-encryption pass and a
redaction registry. Connections gain an explicit `is_demo` marker (one migration) so only
seeded fixtures reach the demo simulator (#205), plus a `credential_status` and a credential
replacement endpoint. A secret-free access posture (`GET /api/v1/access`) drives a shell
banner and Add-connection warnings and doubles as the support export. Both Compose files
deliver every documented setting, enforced by a hermetic trace test, and a packaged
acceptance script is added for the owner to run.

## Technical Context

**Language/Version**: Python 3.12+ (backend), TypeScript 5 / React 19 (frontend)

**Primary Dependencies**: FastAPI, Starlette `SessionMiddleware`, Authlib, `cryptography`
(Fernet / MultiFernet), structlog, SQLAlchemy async + Alembic, uvicorn; Vite, TanStack Query

**Storage**: SQLite default (Postgres optional). One additive migration: `connections.is_demo`.

**Testing**: pytest (TestClient, respx), vitest + Testing Library; serial runner (no xdist)

**Target Platform**: Single Docker Compose stack (Linux container), homelab

**Project Type**: Web application (backend + SPA)

**Performance Goals**: Posture endpoint and credential-status computation are O(connections)
Fernet operations; startup re-encryption is a one-pass loop over five ciphertext columns.

**Constraints**: No secret values in any response or log; fail closed on every incomplete
protected configuration; no new runtime dependency.

**Scale/Scope**: Single operator, tens of connections.

## Constitution Check

| Principle | Status | Notes |
|---|---|---|
| I Provider-agnostic core | PASS | Demo/live routing stays in `providers/registry.py`; no platform strings added to core. |
| II PR-first remediation | PASS | Untouched; remediation now refuses earlier when a credential is missing/unreadable. |
| III Fail closed (non-waivable) | PASS — strengthened | Ambiguous selector, missing allowlist/trust/session secret, unusable key and unacknowledged public bind all refuse start; credential storage without key refuses; unreadable webhook secret refuses; every new knob (`HANGAR_SECRET_KEY_PREVIOUS`) is documented and only narrows or enables rotation. |
| IV Checks are data | N/A | No check changes (spec 004 lane). |
| V Homelab simplicity | PASS | No new service; one launcher module; Compose uses `env_file`. |
| VI Observability | PASS | Posture endpoint; counts-only rotation logs; redaction processor. |
| VII Typed contracts | PASS | OpenAPI updated for posture, credential endpoint, card fields; frontend types regenerated. |
| VIII Honest state (non-waivable) | PASS — strengthened | Demo fixtures labeled; credential-less live connections refused (#205); unreadable credentials named, never simulated. |

Re-check after design: PASS (no Complexity Tracking entries).

## Project Structure

### Documentation (this feature)

```text
specs/003-operator-access-boundary/
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   ├── access-posture.md
│   └── startup-gate.md
├── checklists/requirements.md
└── tasks.md
```

### Source Code (repository root)

```text
backend/src/hangar/
├── __main__.py                      # NEW launcher: binds HANGAR_HOST:HANGAR_PORT
├── config.py                        # selector resolution, gate rules, new settings
├── auth/forward_auth.py             # session expiry/allowlist re-check
├── auth/oidc.py                     # admission helpers reused by the re-check
├── auth/oidc_routes.py              # logout URL encoding, groups stored in session
├── auth/posture.py                  # NEW secret-free access posture
├── persistence/crypto.py            # key classification, MultiFernet, redaction registry
├── persistence/rotation.py          # NEW startup re-encryption pass
├── persistence/models.py, seed.py   # is_demo
├── migrations/versions/a7c3e9d1b2f4_add_connection_is_demo.py   # NEW
├── providers/registry.py            # demo only for is_demo; CredentialMissing otherwise
├── services/connections.py          # credential required, status, replace
├── services/sync.py                 # safe credential failure
├── api/providers.py, api/system.py  # card fields, PUT credential, GET /access
├── logging_redaction.py             # NEW structlog processor
└── main.py                          # error handlers, rotation at startup, redaction wiring
backend/tests/…                      # new unit/integration suites (see tasks.md)
deploy/docker-compose.yml, docker-compose.example.yml, .env.example, Dockerfile (CMD/ENV only)
deploy/acceptance/run.sh, deploy/acceptance/README.md   # NEW packaged acceptance
frontend/src/app/Topbar.tsx, App.tsx (banner), components/ConnectionModals.tsx, lib/api.ts
specs/001-fleet-control-plane/contracts/openapi.yaml    # localized additions
```

**Structure Decision**: Existing web-application layout; all changes are in the lanes this
spec owns, plus a two-line `deploy/Dockerfile` touch (spec 005 lane) recorded as a cross-spec
touch.

## Complexity Tracking

None.
