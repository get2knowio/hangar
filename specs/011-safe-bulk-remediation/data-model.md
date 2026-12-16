# Data Model: Safe Bulk Remediation (spec 011)

Migration `b1c2d3e4f5a6_bulk_runs` (down `c9f0d2e4a6b8`) creates two empty tables.

## `bulk_runs`

| Column | Type | Notes |
|---|---|---|
| `id` | str(32) PK | uuid4 hex |
| `check_id` | str(64) | |
| `kind` | str(32) | server-resolved write kind at plan time |
| `connection_ids` | JSON list \| null | the filter; null = all connections |
| `requested_targets` | JSON list \| null | explicit `[{connection_id, repo_id}]` subset |
| `status` | str(16) | `planned`, `running`, `cancelling`, `completed`, `cancelled`, `interrupted` |
| `planned_by` | str(128) | actor who created the plan |
| `confirmed_by` | str(128) \| null | actor who confirmed |
| `created_at`, `confirmed_at`, `finished_at`, `updated_at` | datetime tz | |
| `lease_owner` | str(32) \| null | process token of the executor |
| `lease_until` | datetime tz \| null | |

## `bulk_targets`

PK `(run_id, seq)`; index `(connection_id, repo_id)`.

| Column | Type | Notes |
|---|---|---|
| `run_id` | str(32) | no FK (history outlives nothing but itself) |
| `seq` | int | plan order |
| `connection_id` | str(64) | |
| `connection_label` | str(128) | snapshot at plan time |
| `repo_id` | str(128) | |
| `disposition` | str(16) | `included` \| `excluded` |
| `exclusion_reason` | str(32) \| null | D3 codes |
| `plan` | JSON \| null | frozen preview summary (below) |
| `plan_digest` | str(80) \| null | spec 009 digest |
| `state` | str(16) | `excluded`, `pending`, `running`, `succeeded`, `skipped`, `failed`, `cancelled` |
| `outcome` | str(32) \| null | D5 codes, plus `in_flight` (another correction is mid-write), `interrupted`, `connection_removed`, `repo_removed`, `credential_unavailable`, `permission_revoked`, `finding_resolved`, `suppressed`, `quota_reserve`, `cancelled`, `error` |
| `pr_url`, `deep_link_url` | str(512) \| null | |
| `audit_id` | int \| null | spec 009 audit row of the last attempt |
| `attempts` | int | |
| `actor` | str(128) \| null | actor of the last attempt |
| `detail` | str(256) \| null | redacted, bounded |
| `started_at`, `finished_at` | datetime tz \| null | |

### Frozen preview summary (`plan` JSON)

`{kind, simulated, path, base_branch, base_revision, branch, title, existing, diff, settings:
[{name,label,current,proposed}], side_effects, deep_link_url, existing_pr_number,
existing_pr_url, branch_exists}` — spec 009's preview minus the full `content` (the diff carries
the change).

## Transitions

```
run:    planned ─confirm→ running ─all terminal→ completed
        planned ─cancel→ cancelled (targets pending→cancelled)
        running ─cancel→ cancelling ─in-flight done→ cancelled
        interrupted ─cancel→ cancelled (targets pending→cancelled)
        running/cancelling ─lease lost→ interrupted ─resume→ running
        completed/cancelled/interrupted ─retry (failed>0)→ running
target: pending → running → succeeded | skipped | failed
        pending → cancelled (cancel)
        running → pending (interrupted; outcome=interrupted)
        failed → pending (retry)
```

## Counts

`summary = {state: count}` and `outcomes = {outcome: count}` are computed with one `GROUP BY`
per read of a run; nothing is cached.
