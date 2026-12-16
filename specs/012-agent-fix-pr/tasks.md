# Tasks — spec 012 (approval-bound agent fix PRs)

Implemented inline in this run (no Agent tool available). `[P]` = parallelizable.

## Phase 1: Foundational

- [ ] T001 Settings `agent_fix_pr` (default false), `agent_fix_pr_per_token_daily` (10, 1..100), `agent_fix_pr_per_repo_hourly` (3, 1..20) in `config.py`; document in `deploy/.env.example` (FR-002, FR-008, FR-011).
- [ ] T002 Contract: `AgentScope.fix_pr`, `TOOL_SCOPES`, new error codes, `ProposedChange`, `OpenFixPrBody`, `FixPrResult`, `FixPlan.proposed_change`/`plan_expires_at`, `AgentTokenList.agent_fix_pr_enabled`/`fix_pr_max_expiry_days` in `agent_contract.py` (FR-001, FR-003, FR-010).
- [ ] T003 `AgentFixRequestRow` model + migration `f2a9c4e7b1d3` (revises `b1c2d3e4f5a6`); update `HEAD` in `tests/integration/test_container_migrations.py` (D4).

## Phase 2: US1 — operator grants fix:pr (P1)

- [ ] T004 `api/agent_tokens.py`: fix:pr only when enabled (409), with explicit repos (422), expiry ≤ 30 (422); list reports enablement; `scopes_available` omits fix:pr when off (FR-001).
- [ ] T005 `api/agent.py` whoami: list `hangar_open_fix_pr` only when scope held AND enabled (FR-002).
- [ ] T006 `auth/posture.py`: `agent-fix-pr` warning (FR-011).

## Phase 3: US2 — bound proposal (P1)

- [ ] T007 `services/agent_fix_pr.py`: MAC key, `encode_plan_id`/`decode_plan_id`, preview limiter, `bind_plan()` computing preview via `RemediationService.preview` with credential attached, every null reason of FR-004, preview sanitizing and 64 KiB cap (FR-003, FR-004, D7).
- [ ] T008 `services/agent_findings.fix_plan`: call `bind_plan` and fill `plan_id`, `diff_preview`, `proposed_change`, `plan_expires_at` and reasons.

## Phase 4: US3/US4 — open the PR (P1/P2)

- [ ] T009 `services/agent_fix_pr.open_fix_pr`: verify MAC/token/target/expiry → replay/in-progress → evaluation/policy/revision/eligibility → limits under a lock → record → `RemediationService.remediate(actor=agent:<id>, plan_digest)` → record outcome (FR-005..FR-008).
- [ ] T010 `api/agent.py`: `POST …/fix-pr` with `require_fix_pr` (scope + switch) (FR-005).
- [ ] T011 `mcp/tools.py`: `hangar_open_fix_pr` TOOLS entry with annotations; handler via `client.request`; summary (FR-009). Update `test_mcp_schemas.py` expectations.

## Phase 5: Tests (constitution VII: II/III/VIII behaviour must be tested)

- [ ] T012 `tests/integration/test_agent_fix_pr_tokens.py`: issuance rules, switch, whoami, posture, agent token cannot issue.
- [ ] T013 `tests/integration/test_agent_fix_pr.py` (demo provider): plan_id issued; each null reason; open succeeds with audit actor; replay; forged/expired/other-token/other-repo/stale-evaluation/policy/revision/not-failing refusals write nothing; limits per token and per repo; cross-connection isolation of limits; switch-off refusal; in-progress refusal; abandoned row.
- [ ] T014 `tests/integration/test_agent_fix_pr_github.py` (respx, live GitHub adapter): preview diff equals operator preview; PR from review branch; default-branch ref never written; moved head → `revision_moved`; head moving between plan and open → `plan_changed` and nothing written.
- [ ] T015 [P] Unit tests for plan-id encoding (tamper, truncation, wrong key) in `tests/unit/test_agent_plan_binding.py`.

## Phase 6: Contract, UI, docs

- [ ] T016 OpenAPI: new path + schemas; `test_agent_contract_sync.py` lists/op count; `npm run gen:api`.
- [ ] T017 `AgentAccess.tsx`: fix:pr option (enabled only when server allows), single connection + repo list, expiry cap; vitest cases.
- [ ] T018 Docs: `docs/agent-mcp.md` (fix:pr section, limits, binding), `docs/agent-workflow.md` + `agent_workflow/hangar.py` docstring (workflow stays read-only), `CHANGELOG.md`.
- [ ] T019 Ledger: new `AGENT-FIX-PR` claim (unverified, mocked tests); update `AGENT-MCP-READONLY` wording/follow-ups; render + check; inventory check.
- [ ] T020 File one follow-up issue: real-provider run of an agent-opened PR (owner accounts). Record its number here and in the ledger.
- [ ] T021 Point CLAUDE.md SPECKIT block at this plan.

## Phase 7: Gates

- [ ] T022 Backend `ruff check . && ruff check ../scripts && mypy && pytest`, `ruff format --check` on new files; `test_upgrade_from_release.py`.
- [ ] T023 Frontend `npm run lint && npm run build && npm test`; release ledger + inventory checks.

## Dependencies

T001–T003 → everything. T007 → T008, T009. T009 → T010 → T011. Tests after their code.
