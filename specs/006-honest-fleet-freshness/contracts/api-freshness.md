# API contract changes: Honest Fleet Freshness (spec 006)

The authoritative contract is `specs/001-fleet-control-plane/contracts/openapi.yaml`; this file lists the additions. Frontend types are regenerated with `npm run gen:api`. All additions are additive; no field is removed.

## New schemas

- `SyncOutcome`: enum `ok | partial | failed`.
- `SyncReason`: enum `provider_error | rate_limited | credential_unavailable | listing_incomplete | repo_errors` (nullable where used).
- `SyncAttempt`: `{trigger, outcome, reason, listing_complete, listed, attempted, observed, failed, deferred, pruned, renamed, requests, retry_after_seconds}` (see data-model.md).
- `Coverage`: `{repos, fresh, stale, failing, never_observed}`.
- `RepoFreshness`: `{last_observed_at: date-time|null, last_attempt_at: date-time|null, sync_error: enum inaccessible|error|rate_limited|null, stale: bool}`.
- `FleetFreshness`: `{connections, degraded_connections, oldest_success_at, newest_attempt_at, coverage: Coverage}`. A connection is **degraded** when its last success is stale or missing, or its last attempt was not `ok`.

## Changed responses

`GET /fleet/overview`
- `summary.synced`: fleet-wide = humanized **oldest** `last_success_at` among the scoped connections ("never" if any has none); single connection = its own.
- `summary.freshness: FleetFreshness` (new).
- `repos[].freshness: RepoFreshness` (new).

`GET /providers` → `connections[]` (ConnectionCard)
- `last_sync_at`: unchanged meaning, now honest (last `ok` attempt).
- `last_success_at` (new, same value), `last_attempt_at` (new), `last_attempt: SyncAttempt|null` (new), `coverage: Coverage` (new), `degraded: bool` (new).

`GET /health`
- `connections[].last_attempt_at`, `connections[].last_outcome` (new). `stale` still from `last_sync_at`.

`GET /repos/{id}` (RepoDetail)
- `freshness: RepoFreshness` (new).

`POST /webhooks/{connection_id}` response
- unchanged shape `{accepted, updated}`; `updated` is false for duplicates, stale or unorderable deliveries and repos the connection does not hold.

## SPA behavior

- Manual refresh polls `last_attempt_at` (an attempt landing, whatever its outcome) instead of `last_sync_at`, then reports the outcome: success only when every refreshed connection's `last_attempt.outcome` is `ok`; otherwise an error toast naming the partial/failed count. No toast claims a refresh succeeded when it did not.
- Topbar: `synced <oldest>` plus a warn chip `N stale` when `degraded_connections > 0`.
- Providers card: three labelled facts — "Last attempt … (outcome · reason)", "Last success …", "Coverage fresh/total (stale, failing)".
- Overview repo table: a `stale` / `failing` marker on rows whose `freshness` says so.
