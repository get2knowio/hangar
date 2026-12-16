# Implementation Plan: Honest Fleet Freshness

**Branch**: `006-honest-fleet-freshness` | **Date**: 2026-12-15 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/006-honest-fleet-freshness/spec.md`

## Summary

Make the cached fleet honest about how fresh it is and keep it correct through failures. The poller records every attempt separately from the last success and derives coverage from per-repo state; discovery paginates to an explicit cap and reports whether the listing was authoritative; reconciliation (delete, archive, rename) runs only on authoritative listings; interrogation is budgeted and fairly rotated; rate limits stop a connection's cycle instead of poisoning snapshots; overlapping triggers are coalesced; webhooks apply PR and CI deliveries idempotently and in order; each attempt counts its provider requests. The UI shows last attempt, last success and coverage separately. A Playwright test times a cold browser to a usable overview at 500 repos across 4 connections.

## Technical Context

**Language/Version**: Python 3.14 (backend), TypeScript 5.6 / React 19 (frontend)

**Primary Dependencies**: FastAPI, SQLAlchemy 2 async, Alembic, APScheduler, githubkit, httpx; TanStack Query; Playwright (perf test)

**Storage**: SQLite (default) / Postgres; one additive migration on top of `c05e7a1b9d42`

**Testing**: pytest + respx + TestClient (backend), vitest (frontend), Playwright (browser timing)

**Target Platform**: single-container homelab (Linux, amd64/arm64)

**Project Type**: web application (backend + SPA)

**Performance Goals**: usable overview < 5 s at 500 repos / 4 connections; 0 provider calls on reads

**Constraints**: no provider call on read paths; per-repo isolation; fail closed on credentials and webhooks

**Scale/Scope**: up to `HANGAR_DISCOVERY_MAX_REPOS` (5000) repos per connection; 500 interrogations per connection per cycle

## Constitution Check

| Principle | Gate | How this plan complies |
|---|---|---|
| I Provider-agnostic | No platform strings in services/domain | Discovery, rate limits, request counting and webhook ordering are expressed in neutral types in `providers/base.py`; all GitHub/Gitea pagination, archived flags, ids, rate-limit headers and payload fields stay in the adapters. Rename/prune are keyed by `(name, connection_id)`. |
| II PR-first remediation | No new mutation paths | No provider writes added. Rename re-keys Hangar's own remediation rows only. |
| III Fail closed | No weaker door | Webhook verification order unchanged (verify before parse, per-connection secret). Credential-unavailable sync records `failed` without any provider call. No new access surface. New env vars are not security gates and are documented. |
| IV Checks are data | — | The only determination touched is `ci_workflow_green` when a newer CI delivery lands, using the same rule as the detector. |
| V Simplicity | No new service | One migration, nullable columns, in-process locks and meters. |
| VI Resilience | Per-repo isolation; sound 304 | Isolation kept and extended (errors recorded per repo). Listing 304s reuse exactly the page they revalidate. Rate limits stop the cycle. Backoff bounded. |
| VII Typed contracts | Generated types | OpenAPI updated, `npm run gen:api`; UI reads structured outcome/coverage fields, never display strings. |
| VIII Honest state | No fabricated freshness | `last_sync_at` only advances on real success; rate limits are never recorded as unknown determinations; webhook deliveries that cannot be ordered are not applied; perf and request numbers are measured, and gaps (real provider, packaged) are recorded as unverified. |

Re-check after design: passes. No Complexity Tracking entries.

## Project Structure

### Documentation (this feature)

```text
specs/006-honest-fleet-freshness/
├── spec.md  plan.md  research.md  data-model.md  quickstart.md  tasks.md
├── contracts/api-freshness.md
└── checklists/requirements.md
```

### Source Code (touched)

```text
backend/src/hangar/
├── config.py                         # HANGAR_SYNC_REPOS_PER_CYCLE, HANGAR_DISCOVERY_MAX_REPOS
├── domain/models.py                  # PrMark, Repo freshness fields, ProviderConnection attempt fields
├── providers/base.py                 # Discovery, DiscoveredRepo, ProviderRateLimited, RequestMeter, WebhookEvent v2
├── providers/github/adapter.py       # paginated conditional discovery, bounded retry, rate-limit mapping, webhook parse
├── providers/github/detection.py     # pr marks, rate-limit propagation, request counting
├── providers/gitea/{adapter,client,detection}.py
├── providers/demo.py                 # non-authoritative discovery
├── persistence/models.py             # new columns
├── persistence/repositories.py       # prune-by-listing, rename re-key, freshness rows
├── migrations/versions/f6a7b8c9d0e1_add_sync_freshness.py
├── services/sync.py                  # attempts, reconcile, budget rotation, locks, meter, rate limits
├── services/webhooks.py              # idempotent ordered apply
├── services/freshness.py             # coverage + fleet freshness (pure)
├── services/overview.py, api/fleet.py, api/providers.py, api/system.py, services/repo_detail.py
└── main.py                           # webhook receiver passes connection (unchanged verification)
frontend/src/  lib/api.ts, app/Topbar.tsx, screens/Providers.tsx, components/RepoTable.tsx, lib/status.ts
frontend/tests/perf/overview.perf.spec.ts, frontend/playwright.perf.config.ts
scripts/perf/seed_overview_fleet.py
.github/workflows/overview-perf.yml
```

**Structure Decision**: existing web-app layout; one new pure service module (`services/freshness.py`) so overview, providers and health share one coverage rule.

## Phases

1. Foundation: seam types, settings, columns + migration, domain fields.
2. US1 (P1): attempt recording, honest `last_sync_at`, coverage, API + UI.
3. US2 (P1): paginated authoritative discovery, reconcile (prune/archive/rename), inaccessible marking.
4. US3 (P2): webhook PR/CI ordering and idempotency.
5. US4 (P2): budget rotation, rate limits + bounded retry, overlap lock, request meter + measurement test, zero-calls read test.
6. US5 (P3): perf seed script, Playwright perf test + config, CI workflow, local timing.
7. Polish: ledger claims, `.env.example`, CLAUDE.md pointer, gates.

## Complexity Tracking

None.
