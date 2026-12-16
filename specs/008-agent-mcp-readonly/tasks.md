---
description: "Task list for spec 008: agent MCP server (read-only release)"
---

# Tasks: Agent MCP Server (read-only release)

**Input**: Design documents from `/specs/008-agent-mcp-readonly/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/, quickstart.md

**Tests**: Required. Constitution III and VIII behavior cannot ship without tests; SC-001–SC-004
name the suites.

## Format: `[ID] [P?] [Story] Description`

---

## Phase 1: Setup

- [X] T001 Record the baseline (backend 664 passed, frontend 58 passed).
- [X] T002 Add the optional extra `mcp = ["mcp~=2.3.0"]` and the `hangar-mcp` console script to `backend/pyproject.toml`; `uv lock`; verify license (MIT) and maintenance.
- [X] T003 Add `agent_access: bool` (`HANGAR_AGENT_ACCESS`, default false) to `backend/src/hangar/config.py`.
- [X] T004 Add `AgentTokenRow` and `AgentVerificationRow` to `backend/src/hangar/persistence/models.py`.
- [X] T005 Add migration `backend/src/hangar/migrations/versions/e8a6c0de4a11_add_agent_tokens.py` (down_revision `f6a7b8c9d0e1`, re-pointed after spec 006 merged) and update `HEAD` in `backend/tests/integration/test_container_migrations.py`.

## Phase 2: Foundational (blocks all stories)

- [X] T006 Create `backend/src/hangar/agent_contract.py`: scopes, error codes, request/response models (`AgentError`, `AgentTokenInfo`, `IssueTokenBody`, `AgentWhoami`, `ResolveResult`, `FindingsPage`, `AgentFinding`, `FixPlan`, `Verification`, …).
- [X] T007 Create `backend/src/hangar/auth/agent_tokens.py`: token format, digest, issue/revoke helpers, `authenticate()` (mode binding, issuer re-admission, expiry, revocation, constant-time), per-token rate limiter, `agent_error()` helper.
- [X] T008 Add the `/api/v1/agent/` branch to `ForwardAuthMiddleware` (`backend/src/hangar/auth/forward_auth.py`): opt-in check, forward-auth peer trust + identity match, token authentication, principal on `request.state`.
- [X] T009 Create operator endpoints `backend/src/hangar/api/agent_tokens.py` (`GET/POST /access/agent-tokens`, `DELETE /access/agent-tokens/{id}`) and register both new routers in `backend/src/hangar/api/__init__.py`.
- [X] T010 Add the `agent_access_enabled` warning to `backend/src/hangar/auth/posture.py`.

## Phase 3: US1 — Narrow, revocable, read-only access (P1) 🎯 MVP

- [X] T011 [US1] `GET /agent/whoami` and scope/inventory dependencies in `backend/src/hangar/api/agent.py`.
- [X] T012 [US1] Tests `backend/tests/integration/test_agent_tokens.py`: disabled by default (agent + issue), issue shows plaintext once + digest only stored, list never returns secret, revoked/expired/malformed/unknown → 401, foreign access mode → 401, issuer removed from allowlist → 401, forward-auth untrusted peer → 403 even with valid token, identity mismatch → 403, OIDC session cookie alone → 401 on agent path, token ignored on non-agent paths, missing scope → 403, out-of-scope connection/repo → 404, rate limit → 429.

## Phase 4: US2 — Resolve and list findings (P1)

- [X] T013 [US2] `backend/src/hangar/services/agent_findings.py`: remote parsing/matching, evaluation id, policy version, sanitizer/redactor, findings builder with counts, filter, cursor pagination, `compliance_established`.
- [X] T014 [US2] `POST /agent/resolve` and `GET /agent/repos/{c}/{r}/findings` in `backend/src/hangar/api/agent.py`.
- [X] T015 [P] [US2] Unit tests `backend/tests/unit/test_agent_remote.py` (scp/ssh/https/enterprise/sub-path Gitea, credentials refused, other schemes refused, `.git` and case).
- [X] T016 [US2] Integration tests `backend/tests/integration/test_agent_findings.py`: duplicate repo names across connections, ambiguous same-host/owner, synced-only inventory, default filter, explicit filters, counts, pagination + stale cursor, suppression, `compliance_established` false with unknowns/coverage gap, UI agreement with `/repos/{c}/{r}` for every check (SC-003), untrusted text sanitized and redacted.

## Phase 5: US3 — Fix plan (P2)

- [X] T017 [US3] Plan builder in `services/agent_findings.py` + `GET …/checks/{check_id}/plan` in `api/agent.py`.
- [X] T018 [US3] Tests in `test_agent_findings.py`: config_pr plan (observation, suggestions separated, validation steps, `plan_id`/`diff_preview` null with reasons), settings_patch/deep_link/report hand-off, read-only connection collapse, suppressed finding guidance, disabled check, stale evaluation id.

## Phase 6: US4 — Verify (P2)

- [X] T019 [US4] `backend/src/hangar/services/verification.py`: request (validation, in-flight + cooldown bounds, before snapshot), background run (credential attach, `provider_for`, bounded `interrogate`, `SyncService._upsert_repo`), result (overlay-free after, verdicts, outcome, revision status, remaining failures), poll (stale-pending timeout).
- [X] T020 [US4] `POST …/verifications` and `GET /agent/verifications/{id}` in `api/agent.py`.
- [X] T021 [US4] Tests `backend/tests/integration/test_agent_verify.py`: fix now passes → verified and UI agrees; mark-merged overlay + still failing → not_verified; closed unmerged PR (pending overlay, still failing); provider down → failed, snapshot untouched; credential missing → failed; in-flight → 409; cooldown → 429; poll never re-reads; expected_revision → inconclusive; stale pending → abandoned (no cooldown); another token cannot read the id; demo → simulated.

## Phase 7: MCP adapter (US1–US4)

- [X] T022 `backend/src/hangar/mcp/client.py`: config from env, bounded httpx client (timeout, size cap, no retries, URL scheme check), error mapping.
- [X] T023 `backend/src/hangar/mcp/tools.py`: tool table (names, descriptions with untrusted-data warning, input schemas, output schemas from `agent_contract`, annotations, required scope, summaries).
- [X] T024 `backend/src/hangar/mcp/server.py` + `__main__.py`: low-level `Server` with scope-filtered `on_list_tools` and `on_call_tool`; fail-fast startup.
- [X] T025 [P] Unit tests `backend/tests/unit/test_mcp_schemas.py`: every tool's input/output schema is valid JSON Schema, sample success and error payloads validate, annotations as contracted, tools hidden by scope, no write tool.
- [X] T026 Integration test `backend/tests/integration/test_mcp_stdio.py`: launch `python -m hangar.mcp` as a subprocess against a live uvicorn (ephemeral port) and drive resolve → list → plan → verify (demo provider; the fake-provider verdict matrix lives in `test_agent_verify.py`) → cooldown → revoke over stdio; revoked token mid-session; write the sanitized transcript to `specs/008-agent-mcp-readonly/contracts/transcript.md` when `HANGAR_WRITE_TRANSCRIPT=1`.

## Phase 8: Contract, frontend, docs, ledger

- [X] T027 Add all nine endpoints and schemas to `specs/001-fleet-control-plane/contracts/openapi.yaml`; `npm run gen:api`.
- [X] T028 [P] `frontend/src/components/AgentAccess.tsx` (issue/list/revoke, token shown once) mounted in `frontend/src/screens/Providers.tsx`; hooks in `frontend/src/lib/api.ts`; test `frontend/tests/unit/agent-access.test.tsx`.
- [X] T029 [P] `docs/agent-mcp.md`: install, enable, issue, client config sample, revoke, proxy routing, threat model, limits, deferred items. Document `HANGAR_AGENT_ACCESS` in `deploy/.env.example` and the CONTRIBUTING configuration table (the settings-trace test requires both).
- [X] T030 File issues: (a) tool 4 `hangar_open_fix_pr` + approval binding + diff-preview seam (depends on #203); (b) real-repo acceptance demo; (c) adapters report the evaluated revision (depends on spec 006). Reference them in docs.
- [X] T031 Ledger: add `AGENT-MCP-READONLY`, `AGENT-TOKEN-BOUNDARY`, `AGENT-VERIFY-HONEST` (status `unverified`, mocked tests, follow-ups); render + check; inventory check.
- [X] T032 CLAUDE.md SPECKIT pointer → this plan; CHANGELOG entry.
- [X] T033 Gates: backend `ruff check . && mypy && pytest`, `ruff check ../scripts`, `ruff format --check` on new files; frontend `npm run lint && npm run build && npm test`.

## Dependencies & Execution Order

Setup → Foundational → US1 → US2 → US3 → US4 → adapter → contract/frontend/docs → gates.
T015, T025, T028, T029 are parallelizable.

## Analysis (speckit-analyze, auto-remediated)

| ID | Category | Finding | Remediation |
|---|---|---|---|
| A1 | Coverage | FR-023 (typed contract) had no test that kept `openapi.yaml` in sync with the server's Pydantic models; `gen:api` alone cannot detect a hand-edited schema drifting. | Added `backend/tests/unit/test_agent_contract_sync.py` (part of T027). |
| A2 | Inconsistency | spec.md said a stuck pending verification becomes `failed`/`timed_out`, so the stuck row also started the 60 s cooldown and blocked a retry even though no provider read finished (found while writing T021). | Renamed the error code to `abandoned`, and exempted it, `credential_unavailable` and `repo_gone` from the cooldown; spec.md, data-model.md and T021 were updated; a regression test asserts that the retry is accepted. |
| A3 | Ambiguity | T026 said "fake provider", but the stdio test runs Hangar in a separate server thread whose provider registry the test does not patch. | The stdio test uses the demo provider (`simulated: true`, honestly `not_verified`); the verdict matrix stays in T021. |
| A4 | Underspecification | T029 said ".env.example (if present)"; `test_settings_trace.py` requires every setting to appear in both `.env.example` and the CONTRIBUTING table. | Both were updated (T003/T029). |
| A5 | Constitution | Every deferral must be an issue: tool 4 → #220, real-repo demo → #221, revision reporting → #222. | Referenced in docs, ledger and spec. |

No CRITICAL findings remain. Coverage: every FR-001..FR-024 maps to at least one task; SC-001..SC-004 map to T026/T012/T016/T021; SC-005 (real repo) is #221.
