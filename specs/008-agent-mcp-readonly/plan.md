# Implementation Plan: Agent MCP Server (read-only release)

**Branch**: `008-agent-mcp-readonly` | **Date**: 2026-12-15 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/008-agent-mcp-readonly/spec.md`

## Summary

Give a coding agent four MCP tools — resolve, list findings, get a fix plan, verify — without
giving it anything the operator has not granted. The MCP server is a **local stdio adapter**
(`hangar.mcp`) that speaks MCP to the agent and calls a small typed HTTP surface on Hangar
(`/api/v1/agent/…`). Hangar computes every answer with the same domain functions the UI uses
(`determination`, `breakdown_from`, `evidence_for`, `kind_for_tier`), so the agent and the UI
cannot disagree about the same evaluation.

Access goes through the spec-003 boundary: `ForwardAuthMiddleware` gains one narrow branch for
the exact prefix `/api/v1/agent/` that requires an operator-issued, hashed, scoped, expiring,
revocable **agent token**, keeps forward-auth's trusted-peer requirement, and binds each token
to the access mode and issuer identity it was created under. The channel is opt-in
(`HANGAR_AGENT_ACCESS=enabled`).

Verification is a new module, `services/verification.py`: an asynchronous, rate-bounded,
single-repo re-interrogation through the existing provider seam, persisted through the
existing sync upsert, reporting before/after determinations from the fresh snapshot **without**
the remediation overlay — so only a fresh provider read can yield `verified_pass`.

## Technical Context

**Language/Version**: Python 3.13 (backend, adapter), TypeScript 5 / React 19 (frontend)

**Primary Dependencies**: FastAPI, Pydantic v2, SQLAlchemy async + Alembic, httpx; new
optional extra `mcp` = the official MCP Python SDK `mcp~=1.30.0` (MIT, maintained by the MCP
project; 1.30.0 released 2026-09-07; see research D7 for why not 2.x), installed where the agent runs, not
in the server image.

**Storage**: Two new tables (`agent_tokens`, `agent_verifications`) in one Alembic migration
`e8a6c0de4a11` on `f6a7b8c9d0e1` (spec 006's; re-pointed at merge). Legacy pre-Alembic databases get them from `create_all` (whole
new tables, so no column reconcile step is needed).

**Testing**: pytest (serial) with TestClient, the in-process MCP `Client`, a real stdio
subprocess against a live uvicorn on an ephemeral port, and a fake provider for verification;
vitest for the agent-access panel.

**Target Platform**: Unchanged single Compose stack. The adapter runs on the agent's machine.

**Project Type**: Web application (backend + SPA) plus a CLI entry point (`hangar-mcp`).

**Performance Goals**: Agent reads are cache-served (no provider call); findings for one repo
are one O(checks) pass. Verification costs exactly one repo interrogation.

**Constraints**: Reads never hit the provider; verify is the only provider call and is bounded;
no platform strings in services/domain; typed contract; no edits to `services/sync.py`.

**Scale/Scope**: 4 tools, 6 agent endpoints, 3 token-management endpoints, 32 checks.

## Constitution Check

| Principle | How this plan complies |
|---|---|
| I. Provider-agnostic core | Remote parsing is generic URL handling against each connection's opaque `base_url` and `owner`; no platform host is hard-coded. Where the provider looks comes from each adapter's declared `OBSERVATIONS` (via `providers/inventory.py`); deep links via `provider.deep_link`. Every lookup is `(connection_id, repo_id)`; verification and rate limits are keyed by the pair. |
| II. PR-first remediation | No write tool. The fix plan never mutates anything. Verification only reads the provider and refreshes Hangar's cached snapshot through the existing upsert. |
| III. Fail closed (gate) | One boundary: the existing middleware. Opt-in flag only opens the surface. Token required on every agent request in every mode; forward-auth peer trust still applies; token bound to mode + issuer allowlist; digest-only storage; constant-time compare; exact prefix `/api/v1/agent/`; revocation per request; credentials never leave Hangar; verification refuses a credential-less live connection (no anonymous read). |
| IV. Checks are data | Plans read catalog data (`label`, `evidence_fail`, `evidence_pass`, `doc_url`, `required_capabilities`) and adapter observation tables. No check logic is added. |
| V. Homelab simplicity | No new service or container. The SDK is an optional extra kept out of the image. Two small tables. |
| VI. Resilience & rate limits | Verification: one repo, one in flight, 60 s cooldown, 60 s timeout, no auto-retry, failures leave the last snapshot. Per-token request budget. |
| VII. Typed contracts | New endpoints in `openapi.yaml`; frontend types regenerated; agent response models are Pydantic models shared by the API (`response_model`) and the MCP output schemas; logic reads structured fields only. |
| VIII. Honest state (gate) | `verified_pass` only from a fresh read; remediated/pending never presented as verified; `observed_revision`, `plan_id`, `diff_preview` are `null` with reasons; demo is `simulated: true`; `compliance_established` refuses on missing coverage. |

No violations; Complexity Tracking is empty.

## Project Structure

### Documentation (this feature)

```text
specs/008-agent-mcp-readonly/
├── spec.md, plan.md, research.md, data-model.md, quickstart.md, tasks.md
├── contracts/agent-api.md        # HTTP surface + error codes
├── contracts/mcp-tools.md        # tool names, schemas, annotations, summaries
├── contracts/transcript.md       # sanitized client transcript (generated by the e2e test)
└── checklists/requirements.md
```

### Source Code (repository root)

```text
backend/src/hangar/
├── agent_contract.py              # NEW Pydantic request/response/error models (pydantic + domain only)
├── auth/agent_tokens.py           # NEW token format, digest, issue, authenticate, rate limit
├── auth/forward_auth.py           # +1 branch for /api/v1/agent/ (calls agent_tokens)
├── auth/posture.py                # +agent-access warning/count (spec 003 file; one addition)
├── config.py                      # +HANGAR_AGENT_ACCESS
├── api/agent.py                   # NEW /agent/* endpoints (principal-gated)
├── api/agent_tokens.py            # NEW /access/agent-tokens operator endpoints
├── api/__init__.py                # include the two routers
├── services/agent_findings.py     # NEW resolve / findings / plan / evaluation id / sanitizing
├── services/verification.py       # NEW bounded single-repo re-evaluation
├── persistence/models.py          # +AgentTokenRow, AgentVerificationRow
├── migrations/versions/e8a6c0de4a11_add_agent_tokens.py   # NEW
└── mcp/                           # NEW stdio adapter
    ├── __init__.py, __main__.py   # entry point `hangar-mcp`
    ├── client.py                  # bounded HTTP client to /api/v1/agent/*
    ├── tools.py                   # tool table: schemas, annotations, scope, summaries
    └── server.py                  # MCP Server wiring (list/call handlers)
backend/tests/
├── integration/test_agent_tokens.py, test_agent_findings.py, test_agent_verify.py
├── integration/test_mcp_stdio.py   # real subprocess over stdio + transcript
└── unit/test_mcp_schemas.py, test_agent_remote.py
frontend/src/components/AgentAccess.tsx (+ Providers.tsx mount, api.ts hooks)
frontend/tests/unit/agent-access.test.tsx
docs/agent-mcp.md
```

## Phases

1. Setup: dependency, settings flag, migration + ORM rows.
2. Foundational: contract models, token service, middleware branch, operator endpoints.
3. US1 tokens (P1) → US2 resolve/findings (P1) → US3 plan (P2) → US4 verify (P2).
4. MCP adapter (spans US1–US4), stdio e2e + transcript, frontend panel, docs, ledger.

## Cross-spec coordination

- **Spec 006** owns `services/sync.py`, adapters and freshness fields. Verification calls the
  existing `SyncService._upsert_repo` and `provider.interrogate`; nothing in `sync.py` is
  edited. If 006 renames `_upsert_repo` or adds freshness fields to the upsert, verification
  inherits them automatically; a rename needs a one-line follow-up.
- **Spec 003** owns `auth/`. This spec adds one branch to `forward_auth.py` and one warning to
  `posture.py`; both are listed as cross-spec touches.
- **Migration**: `e8a6c0de4a11` revises `f6a7b8c9d0e1` (re-pointed after spec 006 merged); the parent re-points `down_revision`
  for whichever PR merges later.

## Complexity Tracking

None.
