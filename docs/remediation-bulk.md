# Bulk remediation (spec 011, experimental)

Bulk remediation applies one check's correction across many repositories, with the same
guarantees as a single-repository fix (spec 009): PR-first, human-triggered, idempotent and
audited. It is **experimental** for the beta: the guarantees below are proven against a faked
GitHub API, not yet against a real provider (#235).

## Plan, review, confirm

1. **Plan.** On the scorecard, click a check's fail count. Hangar enumerates every repository
   in the active connection scope (or every connection, when "all" is selected) and previews
   each failing one with the spec 009 preview: the exact file or settings change and its
   `plan_digest`. Nothing is written and no audit entry is recorded. Each repository that is
   not a target is listed with a typed reason:

   | Reason | Meaning |
   |---|---|
   | `suppressed` | suppressed in the repository's `.hangar.json` |
   | `not_failing` | the current finding is not a failure (passing, unknown, …) |
   | `in_flight` | a Hangar fix is already pending or being applied |
   | `pr_already_open` | the preview found an open Hangar PR for the check |
   | `read_only` | the connection cannot write; the row carries the provider deep link |
   | `credential_unavailable` | the connection's credential is missing, unreadable or isolated |
   | `credential_rejected` | the provider refused the connection's credential (expired, revoked or uninstalled); the connection is marked rejected and its other targets are not previewed |
   | `preview_failed` | the provider could not be read to compute the change |
   | `quota_reserve` | the provider's quota is at the bulk floor (below) |
   | `not_found` | an explicitly requested repository is not tracked |
   | `over_limit` | past 100 included targets per run |

   Repositories are identified by **connection and name**: two connections with a repository of
   the same name are two targets, each with its own preview.

2. **Confirm.** Confirm executes exactly the frozen selection — never a re-enumeration. A plan
   must be confirmed within 60 minutes; after that, plan again. Report and deep-link checks
   are not bulk-eligible (there is nothing to change).

3. **Execution.** Targets run one at a time per connection, with at most
   `HANGAR_BULK_CONCURRENCY` (default 2, range 1–8) connections in parallel; only one bulk run
   executes per instance. Before writing, each target is revalidated: the connection and the
   repository still exist, the credential is usable, the connection can still write, the
   finding is still failing and not suppressed, and the quota is above the floor. The write
   goes through spec 009 with the **frozen digest**: if the change would now differ, nothing
   is written and the target fails with `plan_changed`.

## Outcomes

Each target ends `succeeded`, `skipped`, `failed` or `cancelled` with a typed outcome
(`pr_opened`, `pr_already_open`, `settings_applied`, `simulated`, `plan_changed`,
`permission_revoked`, `permission_denied`, `credential_rejected`, `finding_resolved`,
`timeout`, `rate_limited`, `quota_reserve`, …). `permission_denied` is a write the provider
refused for this repository (a withdrawn grant); `credential_rejected` is the provider
refusing the connection's credential itself (401, or an App that can no longer mint a token):
the target fails, the connection is marked rejected on its card and in the audit log exactly
as a sync would mark it, and nothing is reported as written. `pr_opened` and
`settings_applied` are writes awaiting verification —
never a pass; verification is still "Check with provider" on the repository page. Every
attempt records who started it, and every write attempt has its spec 009 audit entry. Details
are redacted (tokens, credentials in URLs) and bounded before they are stored.

## Cancel, crash, restart, retry

- **Cancel** a planned run discards it. Cancel a running run: pending targets become
  `cancelled`; a target already being written finishes and keeps its real outcome.
- **Crash or redeploy.** A running run whose process stops is shown as `interrupted` (detected
  on startup, on read when its lease expires, and on a clean shutdown). It never resumes on
  its own. **Resume** continues the pending targets only.
- **Timeout after acceptance.** If the provider accepted a PR but the answer was lost, the
  target fails with `timeout`. Retrying reuses spec 009's branch and PR lookup: the existing PR
  is surfaced (`pr_already_open`) and recorded in the audit — no second PR is opened.
- **Retry failed** re-runs failed targets only; succeeded, skipped, excluded and cancelled
  targets are never re-run. A provider rate limit, the quota floor or a refused credential
  defers the remaining targets of that connection as failed (`rate_limited` /
  `quota_reserve` / `credential_rejected`), unsent, for a later retry. Replace the credential
  or reconnect before retrying a `credential_rejected` run; a write the provider then accepts
  clears the connection's rejected state.

## History

Runs and their per-target rows are stored durably (`bulk_runs`, `bulk_targets`). Displayed
counts are computed from those rows on every read, so they are identical after a restart, and
the run keeps its connection labels after the connection is removed. "Recent bulk runs" on the
scorecard lists them.

## Quota

A bulk run never takes a connection below **half the poller's reserve**: with GitHub's 5,000
requests/hour and `HANGAR_SYNC_QUOTA_SHARE=0.8`, the poller stops at 1,000 remaining and bulk
stops at 500, leaving the rest for single-repository actions and agent verification. See
[sync-cost.md](sync-cost.md#bulk-remediation). Only a provider that reports its quota is
bounded this way.

## Bulk writes are off by default

During the beta `HANGAR_BULK_WRITES` defaults to `false`: bulk runs are proven only against
fakes until a real-provider mixed batch (#235) is recorded. With it off, planning still works
(a read-only review of every target) and confirm, resume and retry are refused with
`409 bulk_writes_disabled`. Single-repository remediation is unaffected. Set
`HANGAR_BULK_WRITES=true` to opt in.

Explicit `targets` in a plan request must belong to the requested `connection_ids`; a target
outside that scope refuses the whole request with `422 target_out_of_scope` rather than being
dropped.

## API

`POST /api/v1/checks/{check_id}/bulk-plans`, `GET /api/v1/bulk-runs`,
`GET /api/v1/bulk-runs/{run_id}`, and `POST /api/v1/bulk-runs/{run_id}/{confirm|resume|retry|cancel}`
— see `specs/001-fleet-control-plane/contracts/openapi.yaml`. The unplanned
`POST /checks/{check_id}/remediate-batch` endpoint was removed.
