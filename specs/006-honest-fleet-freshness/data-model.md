# Data Model: Honest Fleet Freshness (spec 006)

One Alembic migration, `f6a7b8c9d0e1_add_sync_freshness` (down_revision `c05e7a1b9d42`). Every new column is nullable, so the pre-Alembic additive reconcile in `persistence/db.py` adds them on a legacy database with no extra step (no backfill: absent means "not yet recorded", never a guessed value).

## `connections` (table) / `ProviderConnection` (domain)

| Column | Type | Meaning |
|---|---|---|
| `last_sync_at` (existing) | timestamptz, null | **Last successful observation**: finish time of the latest `ok` attempt. Exposed also as `last_success_at`. |
| `last_attempt_at` (new) | timestamptz, null | Finish time of the latest attempt, whatever its outcome. |
| `last_attempt` (new) | JSON, null | `SyncAttempt` below. |

### `SyncAttempt` (JSON, also the API shape)

| Field | Type | Notes |
|---|---|---|
| `trigger` | `scheduled` \| `manual` \| `allowlist` | |
| `outcome` | `ok` \| `partial` \| `failed` | `ok` ⇒ authoritative listing and no attempted repo failed. |
| `reason` | null \| `provider_error` \| `rate_limited` \| `credential_unavailable` \| `listing_incomplete` \| `repo_errors` | Most severe cause; null when `ok`. |
| `listing_complete` | bool | Authoritative discovery (R5). |
| `listed` | int | Active (non-archived, allowlisted) repos discovered. |
| `attempted` / `observed` / `failed` / `deferred` | int | `attempted = observed + failed` (+1 when a rate limit stopped mid-repo); `deferred` = listed but not attempted this cycle (budget or stop). |
| `pruned` / `renamed` | int | Reconciliation results (0 on a partial listing). |
| `requests` | int | Provider HTTP requests issued by the adapter during the attempt (excl. auto-retries and App token minting). |
| `retry_after_seconds` | int \| null | Provider reset hint when rate limited. |

## `repos` (table) / `Repo` (domain)

| Column | Type | Meaning |
|---|---|---|
| `last_evaluated_at` (existing) | timestamptz | **Last successful observation** of this repo (fresh read or revalidated 304). |
| `last_attempt_at` (new) | timestamptz, null | Last time a sync tried this repo. Drives fair ordering. |
| `sync_error` (new) | str(32), null | `inaccessible` \| `error` \| `rate_limited`; null after a successful observation. |
| `provider_repo_id` (new) | str(64), null | Provider's stable repo id from discovery (rename matching). |
| `event_state` (new) | JSON, null | `{"watermark": iso, "ci_at": iso\|null, "prs": {"<n>": {"open": bool, "bot": bool, "at": iso}}}` (R7). Null on rows a poll has not rewritten since the upgrade: PR deliveries are then not applied (no orderable baseline). |

Domain additions on `Repo`: `pr_marks: dict[str, PrMark]` (open PRs read by the poll, with `updated_at`), `sync_error`, `last_attempt_at`, `provider_repo_id`. `PrMark(open: bool, bot: bool, at: datetime | None)`.

## Derived: `Coverage`

| Field | Rule |
|---|---|
| `repos` | cached repos in scope |
| `fresh` | `sync_error is None` and `last_evaluated_at` within `stale_after_seconds` |
| `failing` | `sync_error is not None` |
| `stale` | no error, observed, but older than the window |
| `never_observed` | no error and `last_evaluated_at is None` |

`fresh + failing + stale + never_observed = repos`.

## Provider seam additions (`providers/base.py`)

- `DiscoveredRepo(name, provider_id: str | None, archived: bool)` and `Discovery(repos, complete: bool)`.
- `RepoProvider.discover_repos(connection) -> Discovery` (the poller's discovery); `list_repos` stays (names, for callers that need only names) and is derived from it.
- `WebhookEvent` gains `pr_number`, `pr_open: bool | None`, `event_at: datetime | None`, `pr` (summary for the activity strip); `pr_delta` is removed.
- `ProviderRateLimited(retry_after_seconds)`; `RequestMeter` + `count_request()`.

## State transitions (per connection attempt)

```
credential unreadable  → failed / credential_unavailable   (no request)
discovery raises       → failed / provider_error           (backoff)
discovery rate limited → failed / rate_limited             (backoff ≥ reset)
listing partial        → no prune; repos attempted; partial / listing_incomplete
repo rate limited      → stop; partial / rate_limited      (backoff ≥ reset)
any repo failed        → partial / repo_errors
otherwise              → ok   (last_sync_at := now)
```
