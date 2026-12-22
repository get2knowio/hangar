# Feature Specification: Safe Bulk Remediation — one check across a filtered fleet, frozen, bounded and audited

**Feature Branch**: `011-safe-bulk-remediation`

**Created**: 2026-12-16

**Status**: Draft

**Input**: "Before We Announce" prompt 07, *Bound bulk operations and preserve the audit trail*
(verbatim):

> Specify a safe bulk fix for one check across a filtered fleet. Before confirmation, enumerate
> exact connection and repo targets, proposed PRs, settings changes, exclusions and reasons.
> Freeze the reviewed selection, revalidate permissions and current findings at execution, and
> never add newly matching repos implicitly. Define cancellation, partial completion, restart
> and retry of failed targets. Bound concurrency and respect provider limits.
>
> Run a mixed batch with duplicate names across connections, a suppressed check, a read-only
> repo, an existing PR, a provider timeout after acceptance and a revoked grant. Require zero
> out-of-scope changes, no duplicate corrections and an attributable, redacted result for every
> target. Reconcile displayed counts with durable history after restart and connection removal.
> If this cannot be proven, disable bulk writes for the beta and retain single-repo remediation.

Foundation: spec 009 (verified remediation) is merged. Bulk acts ONLY through spec 009's
single-repo path (`RemediationService.preview` / `.remediate` with `plan_digest`), so every
guarantee spec 009 gives one repo — PR-first, branch/PR reuse, preview digest, audited attempts,
no default-branch write — holds per target. Quota discipline follows #229 (`docs/sync-cost.md`).

Scope header (parent session): proof of a mixed batch against a REAL provider needs the owner's
accounts and is deferred to ONE follow-up issue. Everything provable hermetically is built and
tested here. The agent write tool (#220) is out of scope. Release-ledger "Bulk writes" decision
and a new `BULK-REMEDIATION` claim are owned by this spec.

## Clarifications

### Session 2026-12-16 (unattended; recommended answers auto-accepted)

- Q: What is the unit of consent?
  → A: A **plan** (a durable *bulk run* in state `planned`). The operator asks for a plan for one
  check over a filter; Hangar enumerates every in-scope `(connection, repo)` target, previews
  each eligible one through spec 009's preview (exact PR path/branch/diff or settings
  current→proposed, side effects, `plan_digest`), and lists every other target as an exclusion
  with a structured reason. Confirming that plan (by its id, within 60 minutes) is the consent;
  execution acts on exactly the included targets of that plan and nothing else.
- Q: What filter selects the fleet?
  → A: The scorecard's connection scope (`connection_ids`: one, several, or all) plus an
  optional explicit subset of `(connection_id, repo_id)` targets. Identity is always the pair;
  same-named repos under different connections are distinct targets.
- Q: Which checks can be bulk-remediated?
  → A: Only checks whose server-resolved kind is a write (`config_pr` or `settings_patch`).
  Report and deep-link checks are refused with 422 `not_bulk_eligible` (there is nothing to
  change in bulk; their single-repo actions are unchanged).
- Q: Which targets are excluded at plan time, and with what reasons?
  → A: Each excluded target carries one reason code: `suppressed` (the repo's `.hangar.json`
  opts out), `not_failing` (current determination is pass/unknown — the determination is
  recorded), `in_flight` (a Hangar PR is already recorded open or a correction is working),
  `read_only` (the connection lacks the write capability; the deep link is included),
  `pr_already_open` (the provider preview reports an open Hangar PR not recorded locally; its
  URL is included), `credential_unavailable` (missing/unreadable credential or provider
  isolation), `preview_failed` (provider unavailable, rate-limited, or content unsafe — with a
  redacted detail), `quota_reserve` (the provider-reported quota is at the bulk floor),
  `not_found` (an explicitly requested target that does not exist), `over_limit` (beyond the
  100-target cap per run).
- Q: What does "frozen" mean?
  → A: The included targets, each with its frozen preview summary and `plan_digest`, are
  persisted when the plan is created. Execution never re-enumerates the filter: a repo that
  starts failing after planning is not touched. Execution passes the frozen digest to spec
  009, which recomputes the plan from the provider and refuses with `plan_changed` if what
  would be written differs, so no target receives a change the operator did not review.
- Q: What is revalidated per target at execution?
  → A: In order, before any provider write: the connection still exists; the repo still
  exists under it; a credential is attachable; the connection still grants the write the
  check needs (else `permission_revoked`, no deep-link audit noise); the current cached
  determination is still `fail` (else `finding_resolved`, `suppressed`, or — when a Hangar PR is
  now recorded open — `pr_already_open`); then spec 009 recomputes the plan against the
  provider and compares the frozen digest (`plan_changed`). A provider 403 during that read
  or the write is `permission_denied`; a refused credential (401, or a refused App token mint)
  is `credential_rejected` and marks the connection rejected (#256).
- Q: How is concurrency bounded and provider quota respected?
  → A: One bulk run executes at a time per instance (a second confirm/resume/retry is 409
  `bulk_run_active`). Within a run, targets of one connection run strictly one at a time (GitHub
  documents that requests for one credential should be serial), and at most
  `HANGAR_BULK_CONCURRENCY` (default 2, max 8) connections run in parallel. Before each target
  (and each preview at plan time) Hangar reads the provider-reported quota (#229); when
  `remaining` is at or below half of the poller's reserve
  (`(limit − round(limit × HANGAR_SYNC_QUOTA_SHARE)) ÷ 2`, 500 of 5,000 at the defaults) that
  connection's remaining targets are **deferred** (`quota_reserve`), never attempted. A provider
  rate-limit response defers the target and the connection's remaining targets
  (`rate_limited`). Deferred targets are retryable.
- Q: Cancellation?
  → A: Cooperative. `POST …/cancel` moves the run to `cancelling`; no new target starts; a
  target already in a provider call finishes (a write is never abandoned midway, which would
  leave its outcome unknown) and is recorded; every still-pending target becomes `cancelled`;
  the run ends `cancelled`. Cancelling a `planned` run discards it.
- Q: Partial completion?
  → A: A run whose included targets are all terminal ends `completed` even when some failed;
  counts per state are shown. "Partial" is a count, not a hidden state: succeeded, skipped,
  failed, cancelled and excluded are each reported.
- Q: Restart after a crash or redeploy?
  → A: Each executing run holds a lease (process token + expiry, renewed per target). A run in
  `running`/`cancelling` whose lease holder is gone is marked `interrupted` the next time it is
  read; any target left `running` returns to `pending` (its attempt count kept, outcome
  `interrupted`). Nothing resumes on its own: the operator resumes the frozen plan explicitly
  (`POST …/resume`), and every resumed target is revalidated and re-executed through spec 009,
  whose PR/branch reuse makes re-running a target whose write was accepted before the crash a
  no-op (the open PR is found and reported, no second PR).
- Q: Retry?
  → A: `POST …/retry` re-queues only targets in state `failed` (provider error, timeout,
  permission denied, rate-limited/deferred, interrupted-then-failed, partial settings). Succeeded,
  skipped, excluded and cancelled targets are never re-run. Each retry is revalidated in full.
- Q: A provider timeout after the provider accepted the write?
  → A: Recorded as `failed` / `timeout` with the honest detail that the provider may have
  accepted it, and the spec 009 failure audit row is written. A retry re-runs the target: spec
  009 finds the open PR from Hangar's review branch and returns it (idempotent), so no second PR
  is created; bulk then writes ONE audit row (`pr_open`, "found open after an earlier attempt
  failed") so the audit trail records the PR the timed-out attempt actually created.
- Q: What history is durable, and how do counts reconcile?
  → A: Two tables: `bulk_runs` (check, filter, actor who planned, who confirmed, status,
  timestamps, lease) and `bulk_targets` (run, position, connection id **and** a snapshot of its
  label, repo id, disposition, exclusion reason, frozen preview summary and digest, state,
  outcome, PR/deep-link URL, audit id, attempts, last actor, redacted detail, timestamps). No
  foreign key to connections, so the history survives connection removal (as audit rows do).
  Every displayed count is computed from `bulk_targets` rows on each read — never stored or
  held in memory — so counts after a restart or a connection removal equal the history.
- Q: Attributable and redacted?
  → A: Every target result names the run, the actor of its last attempt, its time, and the
  spec 009 audit id of that attempt. Every free-text detail is redacted before it is stored
  (every configured and decrypted secret, URL userinfo) and bounded to 240 characters. The
  spec 009 audit `result` text is redacted the same way.
- Q: What happens to the old `POST /checks/{check}/remediate-batch`?
  → A: Removed. It writes without a frozen, reviewed plan — keeping it would be a second, weaker
  door. Its callers (the scorecard) move to the plan → confirm flow.
- Q: The prompt's fallback ("disable bulk writes for the beta")?
  → A: Every batch guarantee is proven hermetically here; the real-provider proof is owner
  verification. `HANGAR_BULK_WRITES` (default `true`) exists as the documented fallback switch:
  `false` keeps planning (read-only previews) and refuses confirm/resume/retry with 409
  `bulk_writes_disabled`; single-repo remediation is unaffected. The release ledger keeps "Bulk
  writes" `experimental` until the owner's real-provider proof. Whether to ship the beta with
  the switch defaulting to `false` is an owner decision.
- Q: Demo connections?
  → A: Planned and executed through the `DemoProvider` like any target, labelled `simulated`.

## User Scenarios & Testing *(mandatory)*

### User Story 1 — Review the exact batch before anything changes (Priority: P1)

An operator picks a failing check on the scorecard and asks Hangar to fix it fleet-wide. Before
confirming, they see every target by connection and repo with the exact proposed PR or settings
change, and every excluded repo with its reason.

**Independent Test**: Plan a check over two connections with same-named repos, a suppressed
repo, a read-only connection and an open provider PR; assert the plan's targets, previews,
digests and exclusion reasons; assert nothing was written to any provider.

**Acceptance Scenarios**:

1. **Given** `acme/api` and `beta/api` both failing, **When** a plan is created, **Then** both
   are distinct included targets, each with its own path, branch, diff and digest.
2. **Given** a repo whose `.hangar.json` suppresses the check, **Then** it is excluded
   `suppressed`.
3. **Given** a read-only connection, **Then** its repos are excluded `read_only` with the deep link.
4. **Given** the provider reports an open Hangar PR for a repo, **Then** it is excluded
   `pr_already_open` with the PR URL.
5. **Given** a passing repo in scope, **Then** it is excluded `not_failing`.
6. **Given** a report- or link-tier check, **Then** planning is refused 422 `not_bulk_eligible`.
7. **Given** any plan, **Then** no provider write and no audit row occurred.

### User Story 2 — Execute only what was reviewed, revalidated per target (Priority: P1)

**Acceptance Scenarios**:

1. **Given** a confirmed plan, **When** a new repo starts failing the check, **Then** it is not
   touched.
2. **Given** a target whose connection lost its write grant after planning, **Then** it is
   `skipped` / `permission_revoked` and nothing is written.
3. **Given** a target whose credential the provider now refuses (401/403), **Then** it is
   `failed` / `permission_denied`, audited, nothing written.
4. **Given** a target that passes by execution time, **Then** it is `skipped` / `finding_resolved`.
5. **Given** a target whose repository changed since the preview, **Then** it is `skipped` /
   `plan_changed` and nothing is written.
6. **Given** a mixed batch, **Then** every provider write lands only on included targets, only
   on review branches, and each target gets at most one PR.

### User Story 3 — Cancel, finish partially, survive a restart, retry failures (Priority: P1)

**Acceptance Scenarios**:

1. **Given** a running run, **When** cancelled, **Then** no new target starts, the in-flight one
   finishes and is recorded, and the rest are `cancelled`.
2. **Given** a run with failures, **Then** it ends `completed` with counts per state.
3. **Given** the process died mid-run, **When** the run is read, **Then** it is `interrupted`,
   its in-flight target is back to `pending`, and **resume** finishes it without a duplicate PR.
4. **Given** a provider timeout after it accepted a PR, **When** the failed target is retried,
   **Then** the existing PR is reported, no second PR is created, and one `pr_open` audit row
   records it.
5. **Given** retry, **Then** only `failed` targets run again.

### User Story 4 — Durable, attributable, redacted history (Priority: P2)

**Acceptance Scenarios**:

1. **Given** a finished run, **When** the instance restarts, **Then** the run and its counts
   are unchanged and equal the per-target history.
2. **Given** a connection is removed, **Then** its targets' history and counts remain, labelled
   with the connection label recorded at plan time.
3. **Given** a provider error that echoes a secret, **Then** neither the target detail nor the
   audit row contains it.
4. **Given** any target, **Then** its result names the actor, time, run and audit entry.

### User Story 5 — Bounded and quota-aware (Priority: P2)

1. At most one target per connection and at most `HANGAR_BULK_CONCURRENCY` connections are in
   flight at once.
2. At or below the quota floor, the connection's remaining targets are deferred, not attempted.
3. A rate-limit response defers the target and its connection's remaining targets.
4. `HANGAR_BULK_WRITES=false` refuses confirm/resume/retry; planning and single-repo
   remediation keep working.

### Edge Cases

- Confirming a plan older than 60 minutes → 409 `plan_expired`.
- Confirming a run that is not `planned` → 409 `invalid_state`.
- A plan with zero included targets can be inspected but not confirmed (409 `nothing_to_do`).
- Two confirms at once → one wins; the other gets 409 `bulk_run_active`.
- The same target listed twice → enumerated once.
- More than 100 candidates → the first 100 by `(connection, repo)` order are planned, the rest
  excluded `over_limit`.
- Provider isolation drill (spec 007) → live targets excluded `credential_unavailable`.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Planning enumerates every in-scope `(connection, repo)` target for one check and
  records, per target, either an inclusion with spec 009's preview summary and digest, or an
  exclusion with one structured reason (codes above). Planning makes no provider write and no
  audit entry.
- **FR-002**: Only write-kind checks are bulk-eligible; others are refused 422.
- **FR-003**: Execution acts on exactly the included targets of the confirmed plan; it never
  re-enumerates the filter.
- **FR-004**: Each target is revalidated at execution (connection, repo, credential, write
  grant, current finding) and executed through `RemediationService.remediate` with its frozen
  `plan_digest`; any mismatch is `plan_changed` with no write.
- **FR-005**: One run executes per instance; targets of a connection run serially; at most
  `HANGAR_BULK_CONCURRENCY` connections in parallel.
- **FR-006**: The provider-reported quota floor and rate-limit responses defer targets rather
  than attempting them.
- **FR-007**: Cancellation is cooperative and never abandons an in-flight write.
- **FR-008**: A run whose lease holder is gone is `interrupted`; resume re-runs pending targets;
  retry re-runs only failed targets; both revalidate.
- **FR-009**: A retried target whose earlier attempt was accepted by the provider produces no
  second PR (spec 009 reuse) and the PR is recorded in the audit trail.
- **FR-010**: Run and per-target history is durable, survives restart and connection removal,
  and every displayed count is computed from it.
- **FR-011**: Every target result is attributable (run, actor, time, audit id) and every stored
  free-text detail (bulk detail and spec 009 audit result) is redacted and bounded.
- **FR-012**: The legacy unplanned batch endpoint is removed.
- **FR-013**: `HANGAR_BULK_WRITES` (default true) disables bulk writes without affecting planning
  or single-repo remediation; documented with `HANGAR_BULK_CONCURRENCY`.
- **FR-014**: The scorecard offers plan → review → confirm → progress → cancel/resume/retry,
  and lists recent runs with server-computed counts; the UI reads structured codes only.
- **FR-015**: Demo targets are simulated through the `DemoProvider` and labelled.

### Key Entities

- **Bulk run**: one plan for one check over one filter; status `planned → running →
  (cancelling) → completed | cancelled`, or `interrupted`; who planned, who confirmed; lease.
- **Bulk target**: one `(connection, repo)` of a run; disposition `included | excluded`;
  state `excluded | pending | running | succeeded | skipped | failed | cancelled`; outcome code;
  frozen preview summary and digest; result fields.
- **Audit entry** (existing, spec 009): unchanged shape; result text now redacted.

## Success Criteria *(mandatory)*

- **SC-001**: In the hermetic mixed batch (duplicate names across connections, a suppressed check,
  a read-only repo, an existing PR, a timeout after acceptance, a revoked grant), every provider
  write targets an included target's review branch, no target has more than one PR after a
  retry, and every target has an attributable, redacted result.
- **SC-002**: A repo that starts failing after planning receives zero provider requests that write.
- **SC-003**: After a simulated restart and after a connection removal, the run's counts equal the
  per-state count of its target rows.
- **SC-004**: Measured in-flight concurrency never exceeds one per connection or the configured
  bound across connections.
- **SC-005**: Real-provider proof of a mixed batch is recorded by the owner (one follow-up issue);
  until then the ledger keeps "Bulk writes" `experimental` and `BULK-REMEDIATION` below `verified`.

## Assumptions

- The poller's last cached snapshot is the "current finding" for revalidation; the frozen digest
  check reads the provider afresh for the content itself (spec 009).
- GitHub refuses a second open PR for the same head branch (422), so even a library-level retry
  of a PR creation cannot create a duplicate; the hermetic fake models that.
- One Hangar process serves the instance (the image runs one uvicorn worker); the lease also
  covers a second process.
