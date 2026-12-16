# Contract: Bulk remediation API (spec 011)

All under `/api/v1`, behind the access boundary (spec 003). The authoritative schema is
`specs/001-fleet-control-plane/contracts/openapi.yaml` (`BulkRun`, `BulkTarget`, `BulkError`).

## `POST /checks/{check_id}/bulk-plans`

Body: `{ "connection_ids": ["a","b"] | null, "targets": [{"connection_id","repo_id"}] | null }`.
Reads the provider for each eligible target (explicit operator action); writes nothing to any
provider; records no audit entry.

- 200 `BulkRun` (status `planned`).
- 404 unknown check. 422 `{"detail":{"code":"not_bulk_eligible"|"check_disabled","message"}}`.

## `GET /bulk-runs?limit=20`

`{ "runs": [BulkRun without targets], "bulk_writes_enabled": bool }`, newest first.

## `GET /bulk-runs/{run_id}`

`BulkRun` with `targets`. Reading may mark a run `interrupted` (lease lost); it never calls a
provider. 404 unknown.

## `POST /bulk-runs/{run_id}/confirm` · `/resume` · `/retry`

Start (or continue) execution in the background; respond 202 with the `BulkRun`.

- `confirm`: from `planned` only, within 60 min of planning, with ≥ 1 included target.
- `resume`: from `interrupted`; runs `pending` targets.
- `retry`: from `completed`, `cancelled` or `interrupted` with ≥ 1 `failed` target; re-queues
  only `failed` targets.
- 409 `{"detail":{"code": "bulk_writes_disabled" | "bulk_run_active" | "plan_expired" |
  "invalid_state" | "nothing_to_do", "message"}}`.

## `POST /bulk-runs/{run_id}/cancel`

`planned` → `cancelled`; `interrupted` → `cancelled` (pending targets abandoned); `running` → `cancelling` (→ `cancelled` when the in-flight target ends).
200 `BulkRun`; 409 `invalid_state` otherwise.

## `BulkRun`

```
id, check_id, check_label, kind, status, connection_ids, planned_by, confirmed_by,
created_at, confirmed_at, finished_at, expires_at,
summary:  { excluded, pending, running, succeeded, skipped, failed, cancelled }  (all keys)
outcomes: { <outcome code>: n }
included: n, total: n,
can_confirm, can_cancel, can_resume, can_retry: bool,
targets?: [BulkTarget]
```

## `BulkTarget`

```
seq, connection_id, connection_label, repo_id, disposition, exclusion_reason,
state, outcome, plan (frozen preview summary | null), plan_digest,
pr_url, deep_link_url, audit_id, attempts, actor, detail, started_at, finished_at
```

## Removed

`POST /checks/{check_id}/remediate-batch` (spec 011 D11).
