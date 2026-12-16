# Feature Specification: Honest Fleet Freshness

**Feature Branch**: `006-honest-fleet-freshness`

**Created**: 2026-12-15

**Status**: Draft

**Input**: "Before We Announce" prompt **04: Keep cached fleet data honest during failures** (the prompt text in the run brief is authoritative):

> Specify freshness and recovery across scheduled sync, manual refresh and signed webhooks. Show last attempt, last successful observation and partial coverage separately. Preserve the last good snapshot during outages, distinguish unchanged responses from failures and reconcile renamed, archived, deleted or inaccessible repos after authoritative discovery. Never prune on a partial listing. Define what happens beyond the current first 500 refs per connection, with an explicit limit or fair progress.
>
> Test duplicate and out-of-order PR deliveries, missed events, wrong connection, invalid signature, quota exhaustion, overlapping refreshes and one bad repo among healthy ones. Require eventual agreement with the provider, correct bot counts, bounded retries and visible stale status. Measure actual provider requests per cycle including pagination and per-repo calls. With about 500 cached repos across several connections on a documented SQLite host, time the browser to a usable overview in under five seconds, with no provider calls caused by ordinary dashboard reads.

Release-ledger claims owned here (follow-up `spec 04`): SC-001, SC-003, SC-009, SC-010, README-CACHED-READS, README-ETAG-QUOTA, README-WEBHOOK-HMAC.

Owner deferral (run brief): validation against real provider accounts (prompt 03) is deferred. Behavior is proven with respx and fixtures; one follow-up issue tracks the real-provider freshness evidence.

## Clarifications

### Session 2026-12-15 (unattended run; recommended answers auto-accepted)

Grounding: `main` at `ebe7da9`. The prompt's links point at `5ebdb64`; every anchor was re-checked against `main` (see research.md R1).

- Q: What counts as a "successful observation" of a connection? → A: An attempt whose discovery was **authoritative** (every listing page read or revalidated, cap not reached) and in which **every repo it attempted** was observed (fresh read or a revalidated `304`). Its finish time is `last_success_at`. The existing `last_sync_at` field keeps its documented meaning ("last successful sync") and now holds exactly this value; it no longer advances when every interrogation fails.
- Q: How are "last attempt" and "partial coverage" kept separate from it? → A: Every attempt records `last_attempt_at` and a structured attempt summary: outcome (`ok` | `partial` | `failed`), a reason code, listing completeness and counts. Coverage is computed from the per-repo state: in-scope repos split into **fresh** (observed within the stale window, no current error), **stale** (last observation older than the window), **failing** (latest attempt errored) and **never observed**. The three are shown side by side and never merged into one "synced" string.
- Q: What does an "unchanged" response mean versus a failure? → A: A conditional request answered `304 Not Modified` is a successful observation: the repo is fresh and its error clears. A `404`/`403` on the repo's own resource, a transport error, a `5xx` or a rate-limit response is a failure: the snapshot is kept, its observation time does not move, and the repo carries an error code (`inaccessible`, `error`, `rate_limited`).
- Q: What happens to deleted, transferred, access-revoked, renamed and archived repos? → A: Only after **authoritative** discovery: a repo no longer listed is removed from the cache (Hangar cannot tell deletion, transfer and revoked access apart, and all three mean it is no longer in scope); an **archived** repo leaves the active fleet the same way (it cannot change, so it has no hygiene to remediate; unarchiving brings it back on the next discovery); a **renamed** repo (same provider repo id, new name) keeps its snapshot and its connection-scoped remediation state under the new name. A repo that is still listed but whose own read fails is kept with error `inaccessible` and is never pruned for that.
- Q: Which listings are authoritative? → A: A listing is authoritative only when every page was read (or revalidated with `304` against a cached page) and the cap was not reached. A failed page, a rate limit or reaching the cap makes it partial, and nothing is pruned. Demo (offline) connections have no discovery, so their listing is never authoritative.
- Q: What happens beyond the current first 500 refs? → A: Both an explicit limit and fair progress. Discovery paginates to an explicit cap per connection (`HANGAR_DISCOVERY_MAX_REPOS`, default 5000); reaching it marks the listing partial and visible. Interrogation is budgeted per cycle (`HANGAR_SYNC_REPOS_PER_CYCLE`, default 500, the old hard-coded figure) and ordered never-attempted first, then least recently attempted, so every listed repo is attempted within ceil(N ÷ budget) cycles and a new repo is attempted in the next cycle. The deferred count is shown.
- Q: How are duplicate and out-of-order PR deliveries handled? → A: Per PR number. Each repo keeps the set of PRs it knows (open or closed, bot or not) with the provider's event time, plus the time its last poll started reading. A delivery older than what is known for that PR, or older than the last poll, changes nothing; a duplicate changes nothing. `open_prs` and `bot_prs` are counted from the set, so they cannot go negative and bot never exceeds open. A delivery without an orderable timestamp is not applied; the next poll reconciles it.
- Q: CI deliveries? → A: Applied only when newer than the latest CI observation (poll or earlier event), and they update the `ci_workflow_green` determination together with the CI status so the score and the badge never disagree.
- Q: How is "eventual agreement" achieved after missed or misapplied events? → A: The next successful observation of a repo replaces all webhook-derived state with the provider's answer. Webhooks only make the cache fresher in between.
- Q: Wrong connection and invalid signatures? → A: Verification stays per connection and before parsing (unchanged fail-closed rules: unknown connection 404, no secret 503, bad signature 401, nothing applied). A verified delivery naming a repo the connection does not hold changes nothing, and never touches a same-named repo on another connection.
- Q: What are "bounded retries"? → A: Rate-limit responses are retried in-request only when the provider asks to wait at most 60 seconds, at most twice; `5xx` at most twice with short backoff. A longer reset is not slept through: the request fails as quota exhaustion. The sync never loops within a cycle; a failed connection is retried on later cycles with exponential backoff capped at 30 minutes, or the provider's reset hint when that is later. A manual refresh still bypasses backoff (existing behavior) but is coalesced with a running sync.
- Q: Quota exhaustion? → A: A rate-limit response is never recorded as an `unknown` determination (today a rate-limit `403` is read as "forbidden" and overwrites the snapshot with unknowns). It aborts that connection's cycle at once, keeps every snapshot, marks the repo it hit `rate_limited`, counts the rest as deferred, records outcome `partial` (or `failed` when it hit discovery) with reason `rate_limited`, and backs off until the reset hint.
- Q: Overlapping refreshes? → A: One sync per connection at a time. A manual refresh, an allowlist change or a scheduled poll that arrives while that connection is syncing is coalesced (logged, no second provider pass). The existing scheduler guard (`max_instances=1`) stays.
- Q: How are provider requests measured? → A: The adapters count every HTTP request they issue during an attempt (discovery pages and per-repo reads; automatic retries and token minting are not included and are named as such). The count is stored with the attempt summary and logged. A respx test fixes the cost per cycle for a fixture fleet with pagination and checks the counter against the real number of HTTP calls.
- Q: How is "no provider calls on ordinary reads" proven? → A: A test drives overview, scorecard, repo detail, catalog, providers list and health with a respx router that fails on any outbound request, against live (non-demo) connections. The repo picker (`GET /providers/{id}/repos`) is an explicit operator action, not an ordinary read, and stays live; this is recorded.
- Q: How is the browser timing done, and on which host? → A: A Playwright test (`frontend/tests/perf/`) against a backend serving the production SPA build on this run's assigned port, with a SQLite database seeded with 500 repos across 4 connections. "Usable" means the stat tiles, the repo count (500) and the first repo row are visible. It runs on a cold browser context three times; every run must be under 5 s. It runs locally (host recorded in the evidence) and in a CI workflow on a GitHub-hosted runner.
- Q: Does the fleet-wide "synced" indicator keep showing the newest sync? → A: No. Across all connections it shows the **oldest** last success (the weakest link), so one stale connection cannot hide behind a fresh one, plus a structured count of degraded connections. A single-connection view shows that connection's own value.
- Q: Are ETags persisted across restarts? → A: No (unchanged). They stay in memory; a restart costs one full unconditional cycle. Recorded as a known limit, not built here.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Staleness is visible and never hidden (Priority: P1)

An operator opens Hangar during a provider outage. The dashboard still shows the last good data, and says plainly when each connection was last attempted, when it last succeeded, and how much of the fleet is fresh.

**Why this priority**: SC-009 and Principle VIII. Today `last_sync_at` advances even when every repo failed, and the Topbar shows the newest sync across connections, so an outage looks healthy.

**Independent Test**: Make discovery fail for one connection and one repo fail on another; confirm snapshots are unchanged, `last_success_at` did not advance, the attempt outcome and reason are recorded, coverage counts the failing repo, and the UI shows them separately.

**Acceptance Scenarios**:

1. **Given** a connection whose discovery fails, **When** a sync runs, **Then** no snapshot changes, `last_attempt_at` advances with outcome `failed`, `last_success_at` does not advance, and the connection backs off.
2. **Given** one repo whose read fails among healthy ones, **When** a sync runs, **Then** the healthy repos refresh, the bad one keeps its snapshot with an error code, the outcome is `partial`, and `last_success_at` does not advance.
3. **Given** every attempted repo answers `304`, **When** a sync runs, **Then** the outcome is `ok`, `last_success_at` advances and the repos count as fresh.
4. **Given** three connections and one of them stale, **When** the operator opens the fleet view, **Then** the Topbar shows the oldest last success and a degraded indicator, and the Providers page shows last attempt, last success and coverage per connection.
5. **Given** a live connection whose credential cannot be read, **When** a sync runs, **Then** the attempt is recorded as `failed` / `credential_unavailable` and no provider call is made.

---

### User Story 2 - Discovery reconciles the fleet without ever pruning on a partial listing (Priority: P1)

The fleet follows the provider: new repos appear, deleted, transferred and archived repos leave, renamed repos keep their history, and a broken or truncated listing never deletes anything.

**Why this priority**: Pruning on a partial listing destroys the last good snapshot, which is exactly what an outage must not do. Today discovery reads one page (GitHub 100, Gitea 50), so most of a large fleet is invisible.

**Independent Test**: With respx, serve a paginated listing; delete, archive and rename repos between cycles; fail a page; reach the cap. Check what is kept, removed and moved.

**Acceptance Scenarios**:

1. **Given** a connection with 250 repos across three listing pages, **When** a sync runs, **Then** all 250 are discovered.
2. **Given** a complete listing that no longer includes a cached repo, **When** a sync runs, **Then** that repo is removed from the cache and its connection's other repos and same-named repos on other connections are untouched.
3. **Given** a listing page fails or the cap is reached, **When** a sync runs, **Then** nothing is pruned and the attempt reports the listing as partial.
4. **Given** a repo reported archived, **When** a sync runs after a complete listing, **Then** it leaves the active fleet and is not interrogated.
5. **Given** a repo renamed (same provider id, new name), **When** a sync runs, **Then** its snapshot and its open remediation state move to the new name and no duplicate appears.
6. **Given** a listed repo whose own read returns 404/403, **When** a sync runs, **Then** it keeps its snapshot with error `inaccessible` and is not pruned.
7. **Given** a demo connection, **When** a sync runs, **Then** nothing is pruned.

---

### User Story 3 - Webhooks keep counts right under duplication, reordering and misdirection (Priority: P2)

Signed deliveries make the cache fresher between polls without ever corrupting PR, bot and CI state, and a later poll always restores agreement with the provider.

**Why this priority**: Today a duplicated `opened` delivery double-counts and a late `closed` undercounts until the next poll; bot counts drift.

**Independent Test**: Post signed deliveries in duplicate, out of order, for the wrong connection and with a bad signature; check counts, then poll and check agreement.

**Acceptance Scenarios**:

1. **Given** a PR `opened` delivery delivered twice, **When** both are applied, **Then** `open_prs` rises by one.
2. **Given** `closed` arrives before its `opened`, **When** both are applied, **Then** the PR ends closed and counts are unchanged from before either.
3. **Given** a bot PR opened then closed, **Then** `bot_prs` returns to its earlier value and never exceeds `open_prs`.
4. **Given** a delivery older than the last poll, **When** it arrives, **Then** nothing changes.
5. **Given** a missed `closed` event, **When** the next poll runs, **Then** counts equal the provider's.
6. **Given** a delivery signed with connection B's secret posted to connection A, **Then** it is refused (401) and nothing changes; a correctly signed delivery for a repo A does not hold changes nothing, including B's same-named repo.
7. **Given** an older failing CI run delivered after a newer passing one, **Then** the repo stays passing and its `ci_workflow_green` determination agrees.

---

### User Story 4 - Large fleets make fair, bounded, measured progress (Priority: P2)

Beyond 500 repos per connection, every repo is still observed within a known number of cycles; quota exhaustion and overlapping refreshes never multiply provider load, and the request cost of a cycle is measured.

**Why this priority**: SC-010 and the rate-limit discipline in Principle VI.

**Independent Test**: Budget below fleet size and check rotation; raise a rate limit mid-cycle; run two refreshes at once; compare the request counter with respx's call log.

**Acceptance Scenarios**:

1. **Given** 12 repos and a budget of 5, **When** three cycles run, **Then** every repo is attempted at least once, never-attempted repos first.
2. **Given** a rate-limit response on the third repo, **When** the sync runs, **Then** it stops for that connection, makes no further request, keeps every snapshot, records no `unknown` from it, and backs off until the reset.
3. **Given** a manual refresh while the scheduled poll is syncing the same connection, **Then** only one provider pass happens.
4. **Given** a fixture fleet, **When** a cycle runs, **Then** the attempt records the request count and it equals the number of HTTP calls made.
5. **Given** live connections, **When** the overview, scorecard, repo detail, catalog, providers and health endpoints are read, **Then** no provider request is made.

---

### User Story 5 - The overview is usable in under five seconds at ~500 repos (Priority: P3)

**Why this priority**: SC-001; the existing test only times the JSON API for one connection.

**Independent Test**: Seed 500 repos across 4 connections in SQLite, serve the production SPA, time a cold browser load to a usable overview.

**Acceptance Scenarios**:

1. **Given** 500 cached repos across 4 connections, **When** a cold browser opens `/`, **Then** the stat tiles, "500 repos" and the first repo row are visible in under 5 s, three runs out of three.

### Edge Cases

- Discovery returns an empty, complete listing for a live connection: everything is pruned (the provider says the scope is empty). An empty listing from a demo connection prunes nothing.
- A connection with an allowlist: pruning outside the allowlist stays (operator configuration, not discovery). An allowlisted repo absent from a complete listing is pruned like any other.
- A repo renamed onto a name that already has a cached row (rename + create): the stale row with the old provider id is replaced; no two rows share a name.
- A webhook for a repo whose snapshot was never written: nothing applied; discovery picks the repo up.
- Clock skew between provider event times and Hangar's clock: ordering compares provider times with each other where possible and with poll start times otherwise; a skew can at worst ignore or apply one delivery that the next poll corrects.
- A restart loses ETags and the listing cache: the next cycle is a full, unconditional one (correct, just more requests).
- A connection removed while it is syncing: the sync finds no row and records nothing.

## Requirements *(mandatory)*

### Functional Requirements

**Freshness model**

- **FR-001**: Every sync attempt (scheduled, manual, allowlist-triggered) MUST record for its connection: `last_attempt_at` and an attempt summary with trigger, outcome (`ok` | `partial` | `failed`), reason code, whether the listing was authoritative, and counts (listed, attempted, observed, failed, deferred, pruned, renamed, requests).
- **FR-002**: `last_success_at` (stored in, and exposed as, the existing `last_sync_at`) MUST advance only on an `ok` attempt and MUST NOT advance on `partial` or `failed`.
- **FR-003**: Each cached repo MUST carry its last attempt time, its last successful observation time (`last_evaluated_at`) and an error code (`inaccessible` | `error` | `rate_limited`) or none.
- **FR-004**: Coverage MUST be reported per connection and fleet-wide as in-scope, fresh, stale, failing and never-observed counts.
- **FR-005**: The API and UI MUST show last attempt (with outcome), last success and coverage as separate structured fields; the fleet-wide indicator MUST use the oldest last success and a degraded-connection count, never the newest. No value is hardcoded.
- **FR-006**: A revalidated-unchanged response MUST count as a successful observation; a failure MUST NOT.

**Outage and the last good snapshot**

- **FR-007**: A discovery failure, unavailable credential or exhausted quota MUST leave every snapshot unchanged and unpruned, record a `failed` attempt, and back off.
- **FR-008**: A repo whose interrogation fails MUST keep its snapshot and get an error code; other repos MUST continue (per-repo isolation).
- **FR-009**: A rate-limit response MUST NOT be recorded as a check determination. It MUST stop that connection's cycle, defer the remaining repos and back off at least until the provider's reset hint.

**Reconciliation**

- **FR-010**: Discovery MUST be authoritative only when every page was read or revalidated and the cap was not reached.
- **FR-011**: After authoritative discovery, Hangar MUST remove repos no longer listed, remove archived repos from the active fleet, and move a renamed repo's snapshot and connection-scoped remediation state to its new name.
- **FR-012**: Hangar MUST NOT prune from a partial listing. A demo connection's listing is never authoritative.
- **FR-013**: A listed repo whose own read fails MUST be kept with error `inaccessible`.
- **FR-014**: Pruning repos outside an operator's allowlist MUST continue regardless of listing completeness.

**Scale**

- **FR-015**: Discovery MUST paginate to an explicit per-connection cap (`HANGAR_DISCOVERY_MAX_REPOS`, default 5000); reaching it MUST mark the listing partial.
- **FR-016**: Interrogation MUST be budgeted per cycle (`HANGAR_SYNC_REPOS_PER_CYCLE`, default 500) and ordered never-attempted first, then least recently attempted; the deferred count MUST be recorded.

**Concurrency and retries**

- **FR-017**: At most one sync per connection MUST run at a time; overlapping triggers MUST be coalesced without a second provider pass.
- **FR-018**: Retries MUST be bounded: in-request rate-limit retries only when the wait is at most 60 s and at most twice, `5xx` at most twice; no retry loop inside a cycle; connection backoff exponential and capped at 30 minutes or the provider's reset hint if later.

**Webhooks**

- **FR-019**: Webhook verification MUST stay per connection and before parsing (404 unknown connection, 503 no or unreadable secret, 401 bad signature; nothing applied).
- **FR-020**: PR deliveries MUST be idempotent and order-safe per PR number using provider event times and the last poll's start; `open_prs` and `bot_prs` MUST be derived from the tracked set.
- **FR-021**: CI deliveries MUST apply only when newer than the latest CI observation and MUST update the `ci_workflow_green` determination with the status.
- **FR-022**: A delivery without an orderable timestamp MUST NOT be applied. A delivery for a repo the connection does not hold MUST change nothing.
- **FR-023**: The next successful observation of a repo MUST replace webhook-derived state.

**Measurement and reads**

- **FR-024**: Each attempt MUST count the provider HTTP requests the adapter issued (excluding automatic retries and token minting, which MUST be documented as excluded) and record and log the count.
- **FR-025**: A test MUST measure requests per cycle for a fixture fleet including pagination and per-repo calls, and check the counter against the real HTTP call count.
- **FR-026**: Overview, scorecard, repo detail, catalog, providers list and health reads MUST make zero provider calls, proven by a test.

**Performance**

- **FR-027**: With 500 cached repos across at least 4 connections on SQLite, a cold browser MUST reach a usable overview in under 5 s, measured by a Playwright test; the host MUST be recorded.

### Key Entities

- **Sync attempt summary** (per connection, latest): when, trigger, outcome, reason, listing authoritative, counts, request count.
- **Repo freshness** (per repo): last attempt, last observation, error code, provider repo id.
- **Repo event state** (per repo): poll watermark, latest CI observation time, known PRs with open/bot/event time.
- **Coverage** (derived): in-scope, fresh, stale, failing, never observed.

## Success Criteria *(mandatory)*

- **SC-001**: In every tested failure (discovery failure, credential unavailable, quota exhaustion, one bad repo), 100% of previously cached snapshots are still served unchanged, and `last_success_at` does not advance.
- **SC-002**: Zero repos are pruned from a partial listing across all partial-listing tests; deleted, archived and renamed repos are reconciled within one authoritative cycle.
- **SC-003**: Duplicate, reordered, stale and misdirected deliveries leave `open_prs` and `bot_prs` equal to the provider's truth in every test, and the next poll restores exact agreement after a missed event.
- **SC-004**: With N repos and budget B, every repo is attempted within ceil(N ÷ B) cycles.
- **SC-005**: Overlapping refreshes of one connection produce exactly one provider pass.
- **SC-006**: The recorded request count equals the HTTP calls made, and the per-cycle cost of the fixture fleet is recorded in the ledger.
- **SC-007**: Ordinary dashboard reads make 0 provider calls.
- **SC-008**: Cold browser load to a usable overview with 500 repos across 4 connections is under 5 s in 3 of 3 runs on the recorded host.

## Assumptions

- Provider event timestamps (`updated_at`) are second-resolution and roughly synchronized with Hangar's clock (NTP); residual skew is corrected by the next poll.
- GitHub repo listings expose `id` and `archived`; Gitea listings expose `id` and `archived`. A listing entry without an id cannot be matched for renames and is treated as delete + create.
- 4 connections is "several" for the performance proof; 500 repos matches spec 001 SC-001.
- The browser host for local evidence is this run's container (recorded); CI evidence comes from a GitHub-hosted `ubuntu-latest` runner.

## Out of Scope

- Real-provider evidence (prompt 03, owner-deferred): one follow-up issue.
- Persisting ETags or listing caches across restarts; Gitea conditional requests.
- Auto-registering webhooks; repository lifecycle webhooks (`repository` renamed/archived/deleted) — discovery reconciles them.
- Making the repo picker (`GET /providers/{id}/repos`) cached; it is an explicit operator action.
