# Research: Honest Fleet Freshness (spec 006)

## R1. Anchors re-verified against `main` (`ebe7da9`)

The prompt and the ledger cite `5ebdb64`. Every anchor was re-read on `main`:

| Cited (5ebdb64) | On `main` | What it shows |
|---|---|---|
| `sync.py:118-180` (SC-003) | `services/sync.py:117` `budget = 500`, `:166` `refs[:budget]` | Hard cap of 500 refs per cycle; refs beyond 500 are never interrogated, every cycle, in listing order. |
| (SC-009) `last_sync_at` bumps on failure | `services/sync.py:181-186` | `last_sync_at = now()` after the loop runs, even when every repo raised. |
| (SC-009) Topbar newest sync | `api/fleet.py:27-28` `max(syncs)` | Fleet "synced" is the newest last sync, so one fresh connection hides a stale one. |
| `adapter.py:258-268` (SC-001) | `providers/github/adapter.py:253-273` | Discovery reads one page, `per_page=100`, unconditional. |
| Gitea `limit=50` | `providers/gitea/adapter.py:61-77` | Discovery reads one page of 50. |
| `adapter.py:205-250` (SC-010, ETag) | `providers/github/adapter.py:205-251` | Only `/repos/{o}/{r}` is conditional; 403 → `_FORBIDDEN` at `:241-242`. |
| — | `services/webhooks.py:34-41` | `pr_delta` is added blindly: a duplicate `opened` double-counts, `closed` before `opened` nets to zero only by luck, bot sub-count clamped after the fact. |
| — | `services/sync.py:166-180` | `interrogate` returning `None` is skipped silently: an unreadable repo is neither counted nor marked. |

New defect found while grounding: githubkit's `RateLimitExceeded` subclasses `RequestFailed` with status 403, so `_conditional_get` maps an exhausted quota to `_FORBIDDEN` and the detector records `unknown / missing_permission` for that sub-resource; the poisoned snapshot is then written over the good one. And `RetryRateLimit(max_retry=3)` honors any `retry_after`, including a primary-limit reset up to an hour away, so one request can stall the whole poll for hours.

## R2. Successful observation and the meaning of `last_sync_at`

Decision: keep the column and its contract text ("last successful sync"); change *when* it is written (only `ok` attempts). Add `last_attempt_at` and a JSON attempt summary. Rationale: spec 001 already documents `last_sync_at` as the last success and the SPA, `/health` and `is_stale` read it; making it honest fixes all of them without a rename. Alternative rejected: a new `last_success_at` column duplicating the value (two sources of truth).

## R3. Coverage from per-repo state

Decision: derive coverage from `repos.last_evaluated_at` (last observation), `repos.sync_error` and `stale_after_seconds`. Rejected: storing coverage counts on the connection (they go stale the moment the clock moves).

## R4. Reconciliation needs a stable provider id

Decision: listings return `DiscoveredRepo(name, provider_id, archived)`; the sync stores `repos.provider_repo_id`. A name absent from an authoritative listing whose cached `provider_repo_id` appears under a new name is a rename; the row and its `remediations` rows are re-keyed in one transaction (both connection-scoped). Rejected: delete + recreate (loses open fix PR state, re-opens duplicate PRs on the next remediation).

## R5. Authoritative listings and conditional pages

Decision: GitHub listing pages are fetched conditionally with the page body cached in memory per `(connection, path, page)`; a `304` reuses the cached page and is authoritative. Pagination follows `Link: rel="next"` up to the cap. Gitea pages by `page`/`limit` until a short page. A page failure (non-404/403), rate limit or cap → `complete=False`. A 404 on the org endpoint falls back to the user endpoint as today; 403 on both still raises.

## R6. Fair progress

Decision: order by `(last_attempt_at is not None, last_attempt_at, name)`; slice to the budget. Rationale: new repos first satisfies SC-003 (evaluated within one cycle) whenever new repos ≤ budget; least-recently-attempted gives a round robin with bound ceil(N ÷ B). Rejected: random sampling (no bound), alphabetical windows (a rename jumps the queue).

## R7. Webhook idempotency and ordering

Decision: per repo, `event_state = {"watermark": iso, "ci_at": iso|null, "prs": {number: {"open", "bot", "at"}}}`. The poll writes `watermark` = the time it started reading that repo and replaces `prs` with the open PRs it read (event time = PR `updated_at`). A PR delivery with time `t` applies only if `t > watermark` and `t > prs[n].at` (when known). Counts are recomputed as `open = len(open marks)` when the poll provided marks. Rejected: delivery-id dedupe only (does not fix ordering, needs an unbounded table); "webhook triggers re-interrogation" (≈20 requests per delivery, defeats the quota goal).

Clock: provider times vs Hangar's watermark can skew; the next poll corrects any residue (FR-023).

## R8. Quota exhaustion and bounded retries

Decision: a provider-neutral `ProviderRateLimited(retry_after_seconds)` in `providers/base.py`. GitHub: a custom retry decision retries `RateLimitExceeded` only if `retry_after ≤ 60 s`, max 2; otherwise `_conditional_get`/`_paged_cursor` raise `ProviderRateLimited`. Gitea: HTTP 429 (and 403 with `X-RateLimit-Remaining: 0`) raise it. The sync catches it at the connection grain.

## R9. Request measurement

Decision: a `contextvars`-based `RequestMeter` in `providers/base.py`; adapters call `count_request()` at each HTTP call site; `SyncService` opens a meter per attempt. Tests compare it with `respx` call counts. Exclusions (githubkit auto-retries, App token minting) are documented in the attempt docstring and contract.

## R10. Overlap

Decision: `asyncio.Lock` per connection id in `SyncService`; if locked, the trigger returns at once (coalesced). All triggers share the app's single `SyncService`.

## R11. Browser timing host

This container: Linux 6.18, 4 vCPU Intel Xeon @ 2.10 GHz, 15 GiB RAM, Google Chrome for Testing 158 (system install; the Playwright CDN is not reachable from here). CI: GitHub-hosted `ubuntu-latest` (4 vCPU, 16 GiB) with Playwright's Chromium. Backend: uvicorn serving `frontend/dist` with SQLite on local disk, demo-flagged connections (no credentials, so no provider is reachable).
