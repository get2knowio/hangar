---
description: "Task list for spec 006: honest fleet freshness"
---

# Tasks: Honest Fleet Freshness

**Input**: Design documents from `/specs/006-honest-fleet-freshness/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/api-freshness.md, quickstart.md

**Tests**: Required. Constitution VII requires the conditional-request path, cross-connection isolation and a regression test for every defect (R1: `last_sync_at` on failure, newest-sync Topbar, one-page discovery, blind `pr_delta`, rate limit read as forbidden, unbounded rate-limit sleep).

## Format: `[ID] [P?] [Story] Description`

## Phase 1: Setup

- [X] T001 Record the baseline (backend 664 passed, frontend 58 passed) and verify `alembic heads` = `c05e7a1b9d42`.

## Phase 2: Foundational (blocks all stories)

- [X] T002 Add `DiscoveredRepo`, `Discovery`, `ProviderRateLimited`, `RequestMeter`/`count_request()`/`metered()`, and the ordered `WebhookEvent` (pr_number, pr_open, pr_is_bot, event_at, pr summary; drop `pr_delta`) to `backend/src/hangar/providers/base.py`; add `discover_repos` to the `RepoProvider` Protocol.
- [X] T003 Add `sync_repos_per_cycle` (500) and `discovery_max_repos` (5000) settings in `backend/src/hangar/config.py`; document both in `deploy/.env.example`.
- [X] T004 Add `PrMark` and `Repo.pr_marks/sync_error/last_attempt_at/provider_repo_id`, and `ProviderConnection.last_attempt_at/last_attempt` in `backend/src/hangar/domain/models.py`.
- [X] T005 Add nullable columns (`connections.last_attempt_at`, `connections.last_attempt`, `repos.last_attempt_at`, `repos.sync_error`, `repos.provider_repo_id`, `repos.event_state`) and round-trip them in `backend/src/hangar/persistence/models.py`.
- [X] T006 Add migration `backend/src/hangar/migrations/versions/f6a7b8c9d0e1_add_sync_freshness.py` (down_revision `c05e7a1b9d42`, batch downgrade); update `HEAD` in `backend/tests/integration/test_container_migrations.py`.

## Phase 3: US1 — Staleness is visible (P1) 🎯 MVP

- [X] T007 [US1] Rewrite `SyncService.sync_connection` in `backend/src/hangar/services/sync.py` to record a `SyncAttempt` (outcome, reason, counts, requests, trigger) and `last_attempt_at` on every exit path, advance `last_sync_at` only on `ok`, and mark per-repo `last_attempt_at`/`sync_error` (None from interrogate ⇒ `inaccessible`, exception ⇒ `error`).
- [X] T008 [P] [US1] Add `backend/src/hangar/services/freshness.py`: `repo_freshness`, `coverage`, `connection_degraded`, `fleet_freshness` (pure, one pass).
- [X] T009 [US1] Expose freshness in `api/fleet.py` + `services/overview.py` (oldest success, `summary.freshness`, `repos[].freshness`), `api/providers.py` (card fields, one grouped query for coverage), `api/system.py` (`last_attempt_at`, `last_outcome`), `services/repo_detail.py` (`freshness`).
- [X] T010 [US1] Update `specs/001-fleet-control-plane/contracts/openapi.yaml` per contracts/api-freshness.md and regenerate `frontend/src/lib/api-types.ts`.
- [X] T011 [US1] Frontend: refresh polls `last_attempt_at` and reports the outcome honestly (`frontend/src/lib/api.ts`, `Topbar.tsx`, `Providers.tsx`); Topbar stale chip; Providers card shows last attempt / last success / coverage; RepoTable stale/failing marker; labels in `frontend/src/lib/status.ts`.
- [X] T012 [P] [US1] Tests `backend/tests/integration/test_sync_freshness.py`: discovery failure, credential unavailable, one bad repo among healthy ones, all-304 ok, `last_sync_at` regression, fleet oldest-success + degraded count, coverage arithmetic, health fields.
- [X] T013 [P] [US1] Frontend tests `frontend/tests/unit/freshness.test.tsx`: Topbar stale chip, Providers card three facts, refresh toast on partial outcome; update existing topbar/providers tests for the new fields.

## Phase 4: US2 — Authoritative discovery and reconciliation (P1)

- [X] T014 [US2] GitHub `discover_repos`: conditional paginated listing (page-numbered, `per_page=100`, ends on a short page), per-page memory cache for 304, cap → incomplete, org→user fallback, `archived` + `id`, 403 both → raise (`providers/github/adapter.py`); `list_repos`/`list_repo_listings` derive from it.
- [X] T015 [P] [US2] Gitea `discover_repos`: page/limit pagination to the cap, `archived` + `id` (`providers/gitea/adapter.py`); 429 → `ProviderRateLimited` in `providers/gitea/client.py`.
- [X] T016 [P] [US2] Demo `discover_repos` returns `Discovery([], complete=False)` (`providers/demo.py`).
- [X] T017 [US2] Repository helpers in `persistence/repositories.py`: `prune_repos_not_listed`, `rename_repo` (re-key repo + remediation rows, connection-scoped), `repo_sync_state`.
- [X] T018 [US2] Sync reconcile in `services/sync.py`: archived filtered out, renames detected by provider id, prune only when `listing_complete`, allowlist pruning kept, `provider_repo_id` stored.
- [X] T019 [P] [US2] Tests `backend/tests/integration/test_discovery_reconcile.py` (respx GitHub + Gitea): 3-page discovery; deleted pruned; archived removed and not interrogated; rename keeps snapshot + remediation; failed page / cap / rate-limited page prune nothing; inaccessible kept; demo prunes nothing; same-named repo on another connection untouched; listing 304 reuses the page and stays authoritative.

## Phase 5: US3 — Ordered, idempotent webhooks (P2)

- [X] T020 [US3] GitHub and Gitea `parse_webhook` emit `pr_number`, `pr_open`, `pr_is_bot`, `event_at` (PR/run `updated_at`), and a PR summary (`providers/github/adapter.py`, `providers/gitea/adapter.py`).
- [X] T021 [US3] Detection records `pr_marks` from the open-PR read (`providers/github/detection.py`, `providers/gitea/detection.py`); `_upsert_repo` writes `event_state` with the poll watermark.
- [X] T022 [US3] Rewrite `services/webhooks.apply_event` per R7: watermark + per-PR ordering, counts from marks, activity strip kept in step, CI ordering with `ci_workflow_green` determination; unorderable or unknown-repo deliveries change nothing.
- [X] T023 [P] [US3] Tests `backend/tests/integration/test_webhook_ordering.py`: duplicate, closed-before-opened, bot counts, stale-before-poll, missed event then poll, wrong-connection signature 401, unknown repo, same-named repo isolation, CI out-of-order + determination, no timestamp, legacy row without event_state; update `tests/unit/test_webhook_signature.py` / `test_gitea_webhook_signature.py` / security tests for the new event shape.

## Phase 6: US4 — Fair, bounded, measured (P2)

- [X] T024 [US4] Budget rotation in `services/sync.py` (never-attempted first, then oldest `last_attempt_at`; `deferred` recorded).
- [X] T025 [US4] Bounded GitHub retry policy (rate limit retried only if wait ≤ 60 s, max 2; 5xx max 2) and `RateLimitExceeded` → `ProviderRateLimited` before the 403 mapping in `_conditional_get` and `_paged_cursor` (`providers/github/adapter.py`, `detection.py`).
- [X] T026 [US4] Sync handles `ProviderRateLimited`: stop the connection's cycle, keep snapshots, mark the repo, back off ≥ reset hint (`services/sync.py`).
- [X] T027 [US4] Per-connection `asyncio.Lock`; overlapping triggers coalesced; `trigger` threaded from scheduler / manual / allowlist endpoints (`services/sync.py`, `api/providers.py`).
- [X] T028 [US4] Request meter: `count_request()` at every GitHub/Gitea HTTP call site; meter opened per attempt; count stored and logged.
- [X] T029 [P] [US4] Tests `backend/tests/integration/test_sync_budget_and_overlap.py`: rotation bound, new repos first, rate limit mid-cycle (no further requests, no unknowns, backoff ≥ reset), bounded retry decision unit cases, concurrent triggers → one pass.
- [X] T030 [P] [US4] Test `backend/tests/integration/test_request_measurement.py`: fixture fleets (1, 100, 250 repos; per-cycle budget capped so the suite stays fast) on GitHub, meter == respx call count, per-repo cost and pagination cost printed and asserted; second cycle with listing 304.
- [X] T031 [P] [US4] Test `backend/tests/integration/test_reads_make_no_provider_calls.py`: live GitHub + Gitea connections with cached repos; overview, scorecard, repo detail, catalog, policy, providers, health, audit with a respx router that fails on any request.

## Phase 7: US5 — Browser timing (P3)

- [X] T032 [US5] `scripts/perf/seed_overview_fleet.py`: migrate a fresh SQLite DB and insert N repos across K demo-flagged connections with realistic snapshots.
- [X] T033 [US5] `frontend/playwright.perf.config.ts` + `frontend/tests/perf/overview.perf.spec.ts`: cold context ×3, usable = tiles + "500 repos" + first row, each < 5000 ms, timings attached and printed; optional `HANGAR_PERF_CHROME`.
- [X] T034 [US5] `.github/workflows/overview-perf.yml`: seed, build SPA, serve on 8106, install Playwright Chromium, run the perf test, upload the report.
- [X] T035 [US5] Run locally on port 8106 with the system Chrome; record host and timings in the ledger.

## Phase 8: Polish

- [X] T036 Update ledger claims SC-001, SC-003, SC-009, SC-010, README-CACHED-READS, README-ETAG-QUOTA, README-WEBHOOK-HMAC with mocked evidence and honest missing proof (the existing claims cover every spec 006 success criterion, so no new claim was added); `render --write`, `check`, `check --view`.
- [X] T037 File one follow-up issue for real-provider freshness evidence; reference it from the ledger.
- [X] T038 Point the CLAUDE.md SPECKIT block at this plan.
- [X] T039 Run all gates: `ruff check .`, `ruff check ../scripts`, `ruff format --check` on new files, `mypy`, `pytest`; `npm run lint && npm run build && npm test`; `scripts/check_inventory.py check`.

## Dependencies

Phase 2 blocks everything. US1 (T007) precedes US2 sync work (T018) and US4 sync work (T024, T026, T027) because they all edit `sync_connection`. US3 depends on T021 (marks) and T002. US5 depends on US1 UI fields only for the seed data shape.

## Parallel Opportunities

T008, T012, T013, T015, T016, T019, T023, T029–T031 touch separate files.

## Review (Step 7) — confirmed defects, each with a regression test

- [X] R1 CI webhook deliveries for a non-default branch (or an undeterminable branch) changed the repo's CI status and, with this spec, its `ci_workflow_green` determination. GitHub and Gitea `parse_webhook` now ignore them (`tests/unit/test_webhook_signature.py`, `tests/unit/test_gitea_webhook_signature.py`).
- [X] R2 Rename chains (a→b while b→c) deleted b's snapshot and remediation overlays; swaps (a↔b) were not reconciled; a rename confirmed after the new name was already observed overwrote the fresher row. `rename_repos` moves all renames together through temporary names (`tests/integration/test_discovery_reconcile.py`: chain, swap, fresher).
- [X] R3 Cached GitHub listing pages held whole repo objects (tens of MB per connection at the cap); only the four fields discovery reads are kept.
