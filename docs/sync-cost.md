# What a sync costs a provider's rate limit

Every poll cycle reads each repository it interrogates from the provider. This page records
what one repository costs, which reads are conditional, how a cycle is kept inside a
connection's hourly quota, and what has and has not been measured. Issue #226 is the history.

## Per-repository cost (GitHub)

Measured with respx-mocked GitHub by
[`test_request_measurement.py`](../backend/tests/integration/test_request_measurement.py), which
asserts these numbers; run it with `pytest tests/integration/test_request_measurement.py -q -s`
to print them.

| Repository shape | Before #226 | Now: first read | Now: unchanged repo, next cycle |
|---|---|---|---|
| Typical (README, LICENSE, CONTRIBUTING, a lockfile, Dependabot config, one workflow, source) | 50 requests, every cycle | 17 requests | 14 requests, of which 12 are `304 Not Modified`; **2 quota-consuming** (was 49) |
| No readable head commit (every endpoint 404s) | 65 | 65 | 65 |

Plus one listing request per 100 repositories per connection (conditional; an unchanged page
is a 304).

Where the saving comes from:

1. **One tree read answers the file checks.** The adapter reads the default branch's head
   commit (`GET /repos/{o}/{r}/commits/{branch}`), then that commit's tree once
   (`GET /repos/{o}/{r}/git/trees/{sha}?recursive=1`). File presence (`README`, `LICENSE`,
   `SECURITY.md`, Dependabot/Renovate configs, lockfiles, …), the workflow list and the
   binary-artifact scan come from that one tree instead of one contents probe per path.
   Files whose *content* is evaluated (workflows, Dependabot config, Dockerfile, the
   suppressions file) are read as blobs by object id and cached per connection, so an
   unchanged file is never read twice.
2. **Unchanged commit, unchanged tree.** The tree is cached by `(connection, repository)`
   against the head SHA; when the head has not moved, no tree or blob is re-read.
3. **Conditional reads for every other sub-resource.** Branch protection, workflow
   permissions, code scanning, the latest release, Actions runs, pull requests, Dependabot
   alerts, the organization's 2FA setting, Dependabot security updates and the dependency-graph
   comparison are sent with
   `If-None-Match`; the projected answer is remembered per connection, and a 304 is answered
   from it. Two reads in the typical shape still cost quota on an unchanged poll because
   they cannot be answered with a 304: the vulnerability-alerts probe (`204`/`404`, no body
   to tag) and the signed-commits setting (a `404` when the branch is unprotected).

### Honest fallbacks

- **Truncated tree** (GitHub stops at 100,000 entries / 7 MB): a path the tree lists is
  present; a path it does *not* list is **not** reported absent. It is probed directly,
  pinned to the same commit (`?ref={sha}`), and if that probe is forbidden or fails the check
  is `unknown` with the reason. The binary-artifact scan is `unknown` (undeterminable) on a
  truncated tree.
- **Empty repository** (`409` on the head commit): no files, no revision; file checks
  evaluate against an empty tree, as they did before.
- **Head commit unreadable** (403/404/other): the adapter falls back to the per-path
  contents probes it used before #226 (the 65-request row), with the same `unknown` reasons.
- **A 304 Hangar has nothing remembered for** (after a restart, or an evicted entry) is
  re-sent unconditionally; a provider that answers 304 to an unconditional request fails the
  read rather than inventing an answer.

ETags, remembered answers, trees and blobs are **memory-only**. After a restart the first
cycle pays the first-read cost again.

## Bounding a cycle by the provider's quota

GitHub reports `X-RateLimit-Limit`, `X-RateLimit-Remaining` and `X-RateLimit-Reset` on every
response; the adapter records the latest values per connection. Before interrogating each
repository the poller checks two limits (setting: `HANGAR_SYNC_QUOTA_SHARE`, default `0.8`):

- **Per-cycle allowance**: `limit × share × poll_interval ÷ 3600` quota-consuming requests.
  304 responses are not counted (GitHub documents that a 304 to a conditional request does not
  count against the primary rate limit — see the open item below).
- **Reserve**: stop once `remaining ≤ limit − round(limit × share)`. The reserve is left for
  operator actions, agent verification and other tools sharing the token. When the reserve
  stops a cycle the connection backs off until the reported reset time.

The check runs *before* each repository, so one cycle can overshoot the allowance by at most
one repository's cost. Repositories not reached are **deferred**, not failed: they keep their
last snapshot, the attempt records `budget_stop` (`request_budget` or `quota_reserve`) and
`quota_remaining`, and least-recently-attempted repositories go first next cycle. The
existing `HANGAR_SYNC_REPOS_PER_CYCLE` (default 100) still applies on top.

### The arithmetic at the defaults (GitHub, 5,000 requests/hour, 300 s poll, share 0.8)

| Quantity | Value |
|---|---|
| Per-cycle allowance | 5,000 × 0.8 × 300 ÷ 3600 ≈ **333** quota-consuming requests |
| Poller spend per hour | 12 cycles × 333 ≈ 4,000, plus at most one repository's overshoot per cycle |
| Reserve never spent by the poller | 5,000 − 4,000 = **1,000** per hour |
| Cold start, typical repositories (17 each) | ~20 repositories per cycle → 50 repositories in ~3 cycles (15 min), 100 in ~5 (25 min) |
| Steady state, unchanged typical repositories (2 each) | the 100-repository cap (~200 requests) binds before the allowance: a fleet of up to 100 repositories per connection is refreshed every cycle |

A connection with more than 100 repositories is rotated: at the default cap it is fully
refreshed every ⌈N ÷ 100⌉ cycles, so beyond ~300 repositories some exceed the default
`HANGAR_STALE_AFTER_SECONDS` (15 min) and show as stale. To keep such a fleet fresh, raise
`HANGAR_SYNC_REPOS_PER_CYCLE`; on GitHub the quota allowance then decides (~166 unchanged
repositories per cycle, so a 500-repository org every 3 cycles, with a first pass of ~2 h).

Before #226 the same org cost 500 × 50 = 25,000 requests per cycle with nothing stopping it
short of the provider's own 403/429.

The allowance is per cycle and per connection, so manual refreshes and several connections
that share one token can spend more than `limit × share` in an hour; the reserve check is
what bounds those, because `remaining` is what the provider reports for the token itself. A
quota report from a window that has already reset is not treated as the reserve.

A repository that changes every cycle costs more than the steady-state figure; the allowance
still caps the cycle, so a busier fleet rotates more slowly rather than exhausting the quota.
Lower `HANGAR_SYNC_QUOTA_SHARE` when the token is shared with other heavy users.

## Bulk remediation

A bulk remediation run (spec 011, [remediation-bulk.md](remediation-bulk.md)) spends the
reserve the poller leaves, never all of it: before each target it checks the provider's
reported quota and stops that connection's targets once `remaining ≤ reserve ÷ 2` (500 of
5,000 at the defaults). The rest of that connection's targets fail as `quota_reserve` and
can be retried after the reset; a 403/429 rate limit does the same as `rate_limited`. A
connection is written one target at a time, at most `HANGAR_BULK_CONCURRENCY` connections in
parallel, and a run includes at most 100 repositories. Planning previews each included
target (a few reads each) and is bounded the same way: a target at the floor is excluded as
`quota_reserve`.

## Gitea

Gitea reports no rate-limit headers, so only `HANGAR_SYNC_REPOS_PER_CYCLE` bounds it (at the default, ~100 × 9 = 900 requests per cycle). File
checks use the same approach: one branch read for the head commit, one
`git/trees/{sha}?recursive=true` read, and per-file reads pinned to `?ref={sha}`. A tree that
is truncated, or whose `total_count` exceeds the entries returned, is treated as partial:
unlisted paths are probed, never reported absent. The mocked typical Gitea repository costs 9
requests (`test_tree_reads.py`); Gitea requests are not conditional.

## The evaluated revision (#222)

The head SHA read above is recorded on the snapshot as `observed_revision`. The agent surface
reports it on findings and fix plans, and `hangar_verify_fix` compares an agent's
`expected_revision` with it (see [agent-mcp.md](agent-mcp.md)). A CI webhook that updates a
snapshot without a fresh read clears the revision (`revision_superseded`) rather than letting
the old SHA vouch for new state. Demo connections report no revision, with the reason.

## Still open

Everything above is measured against mocked providers. What a real GitHub organization costs
across several unchanged cycles — including whether 304s are in fact free of quota — has not
been measured; that is tracked in #225.
