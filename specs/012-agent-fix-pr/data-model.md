# Data model — spec 012

## Plan binding (`plan_id`, not stored)

`fp1.` + base64url(JSON payload) + `.` + base64url(HMAC-SHA256(process key, payload bytes))

| Field | Meaning |
|---|---|
| `t` | agent token id |
| `c`, `r`, `k` | connection id, repo id, check id |
| `ev` | spec-008 `evaluation_id` at issue |
| `pv` | `policy_version` at issue |
| `rev` | snapshot `observed_revision` (null on demo) |
| `pd` | spec-009 `plan_digest` of the previewed change |
| `sim` | demo/simulated |
| `exp` | expiry, epoch seconds (issue + 900) |

## `agent_fix_requests` (migration `f2a9c4e7b1d3`, revises `b1c2d3e4f5a6`)

| Column | Type | Notes |
|---|---|---|
| `id` | str(32) PK | `fx_` + 12 hex |
| `token_id` | str(32) | indexed with `requested_at` |
| `connection_id` | str(64) | indexed with `repo_id`, `requested_at` |
| `repo_id` | str(128) | |
| `check_id` | str(64) | |
| `plan_hash` | str(64) | SHA-256 of the presented `plan_id`; indexed |
| `status` | str(24) | `in_progress`, `opened`, `reused_branch`, `already_open`, `simulated`, `plan_changed`, `failed`, `abandoned` |
| `requested_at` | datetime tz | |
| `completed_at` | datetime tz, null | |
| `pr_url` | str(512), null | |
| `pr_number` | int, null | |
| `branch` | str(255), null | |
| `audit_id` | int, null | the spec-009 audit row |
| `detail` | str(256), null | redacted failure text |

No foreign keys (history outlives a connection, like the audit log and bulk runs).
