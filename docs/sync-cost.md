# What a sync costs a provider's rate limit

Every poll cycle reads each repository it interrogates from the provider. This page records
what one repository costs, which reads are conditional, how a cycle is kept inside a
connection's hourly quota, and what has and has not been measured. Issue #226 is the history.

## Per-repository cost (GitHub)

Measured with respx-mocked GitHub by
[`test_request_measurement.py`](../backend/tests/integration/test_request_measurement.py), which
asserts these numbers; run it with `pytest tests/integration/test_request_measurement.py -q -s`
to print them.

| Repository shape | Before #226 | After #229 (first / unchanged) | Now: first read | Now: unchanged repo, next cycle |
|---|---|---|---|---|
| Typical (README, LICENSE, CONTRIBUTING, a lockfile, Dependabot config, one workflow, source; protected branch) | 50 requests, every cycle | 16 / 13 (2 quota-consuming) | 18 requests (15, plus the dependency-graph read from #110, the README blob `readme_badges` reads, #263, and the private-vulnerability-reporting read, catalog v3) | 14 requests, of which 13 are `304 Not Modified`; **1 quota-consuming** (was 49) |
| No readable head commit, unprotected branch (every endpoint but a few 404s) | 65 | 65 / 65 | 14 | 14 |

Figures include the organization read (`/orgs/{org}`, for the 2FA check) each repository's
interrogation makes. Plus one listing request per 100 repositories per connection
(conditional; an unchanged page is a 304).

Per endpoint, for one typical repository (asserted by
`test_each_endpoint_is_read_at_most_the_locked_number_of_times`, so a change that adds a read
fails by name):

| Endpoint | First read | Unchanged, next cycle |
|---|---|---|
| `GET /repos/{o}/{r}` | 1 × 200 | 1 × 304 |
| `GET …/commits/{branch}` (head commit) | 1 × 200 | 1 × 304 |
| `GET …/git/trees/{sha}?recursive=1` | 1 × 200 | — (same head SHA) |
| `GET …/git/blobs/{sha}` (workflow, Dependabot config, README for `readme_badges`) | 3 × 200 | — (same blob SHAs) |
| `GET …/branches/{branch}/protection` (also answers signed commits) | 1 × 200 | 1 × 304 |
| `GET …/actions/permissions/workflow` | 1 × 200 | 1 × 304 |
| `GET …/code-scanning/analyses` | 1 × 200 | 1 × 304 |
| `GET …/releases/latest` | 1 × 200 | 1 × 304 |
| `GET …/pulls` | 1 × 200 | 1 × 304 |
| `GET …/actions/runs` | 1 × 200 | 1 × 304 |
| `GET …/dependabot/alerts` | 1 × 200 | 1 × 304 |
| `GET …/vulnerability-alerts` | 1 × 204 | 1 × 204 (**quota**) |
| `GET …/automated-security-fixes` | 1 × 200 | 1 × 304 |
| `GET …/dependency-graph/compare/{head}...{head}` (#110) | 1 × 200 | 1 × 304 |
| `GET …/private-vulnerability-reporting` (catalog v3; public repositories only — not sent where the repository read says private or internal) | 1 × 200 | 1 × 304 |
| `GET /orgs/{org}` | 1 × 200 | 1 × 304 |
| **Total** | **18** | **14 (1 quota-consuming)** |

A read that answers 404 has no body to revalidate, so it is sent unconditionally and costs
quota on every cycle. On a real repository each absent resource adds one: an unprotected
default branch (protection 404), no release (`releases/latest` 404), no code-scanning
analyses. The head-less row above is that case for almost every endpoint.

Where the saving comes from:

1. **One tree read answers the file checks.** The adapter reads the default branch's head
   commit (`GET /repos/{o}/{r}/commits/{branch}`), then that commit's tree once
   (`GET /repos/{o}/{r}/git/trees/{sha}?recursive=1`). File presence (`README`, `LICENSE`,
   `SECURITY.md`, Dependabot/Renovate configs, lockfiles, …), the workflow list and the
   binary-artifact scan come from that one tree instead of one contents probe per path.
   Files whose *content* is evaluated (workflows, Dependabot config, Dockerfile, the
   suppressions file, the README for `readme_badges`) are read as blobs by object id and cached per connection, so an
   unchanged file is never read twice.
2. **Unchanged commit, unchanged tree.** The tree is cached by `(connection, repository)`
   against the head SHA; when the head has not moved, no tree or blob is re-read.
3. **Conditional reads for every other sub-resource.** Branch protection, workflow
   permissions, code scanning, the latest release, Actions runs, pull requests, Dependabot
   alerts, the organization's 2FA setting, Dependabot security updates, the dependency-graph
   comparison and the private-vulnerability-reporting setting are sent with
   `If-None-Match`; the projected answer is remembered per connection, and a 304 is answered
   from it. One read in the typical shape still costs quota on an unchanged poll because it
   cannot be answered with a 304: the vulnerability-alerts probe (`204`/`404`, no body to
   tag).
4. **Signed commits from the protection body.** GitHub's branch-protection body carries
   `required_signatures.enabled`, the value the dedicated
   `…/protection/required_signatures` endpoint returns, so the signed-commits check reads it
   from the protection read already made. An unprotected branch (protection 404) cannot
   require signatures — the dedicated endpoint 404s too, which was always a fail — so it is
   not read either. Only a protection read that is forbidden (403) or whose body does not
   state the field falls back to the dedicated read, with its 403 → `unknown` as before.
5. **One root read for a repository with no tree.** When no tree can be read (no readable
   head commit, or the tree read fails), every file question used to be a contents probe of
   its own, about 50 of them. Contents access is granted per repository, never per path, and
   every path lives under the root, so one read of the root directory (pinned to the head when
   there is one) settles them all when it is decisive: a 404 or an empty listing means every
   probe would 404 (absent), a 403 means every probe would 403 (`unknown`, missing
   permission). A root listing with entries settles nothing, and each path is probed as
   before. Tests assert that the settled snapshot equals the one the per-path probes produce.

### Honest fallbacks

- **Truncated tree** (GitHub stops at 100,000 entries / 7 MB): a path the tree lists is
  present; a path it does *not* list is **not** reported absent. It is probed directly,
  pinned to the same commit (`?ref={sha}`), and if that probe is forbidden or fails the check
  is `unknown` with the reason. The binary-artifact scan is `unknown` (undeterminable) on a
  truncated tree.
- **Empty repository** (`409` on the head commit): no files, no revision; file checks
  evaluate against an empty tree, as they did before.
- **Head commit unreadable** (403/404/other): the adapter reads the root directory once; when
  that is decisive (404, empty, 403) it answers every file question from it, otherwise it
  falls back to the per-path contents probes it used before #226, with the same `unknown`
  reasons.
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
| Cold start, typical repositories (18 each) | ~18 repositories per cycle → 50 repositories in ~3 cycles (15 min), 100 in ~6 (30 min) |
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

Gitea reports no rate-limit headers, so only `HANGAR_SYNC_REPOS_PER_CYCLE` bounds it (at the
default, at most ~100 × 9 = 900 requests per cycle, ~600 when nothing changed). File checks
use the same approach: one branch read for the head commit, one
`git/trees/{sha}?recursive=true` read, and per-file reads pinned to `?ref={sha}`. A tree that
is truncated, or whose `total_count` exceeds the entries returned, is treated as partial:
unlisted paths are probed, never reported absent.

Gitea requests are not conditional, so the saving on an unchanged repository is content
addressing: the tree is remembered by the head commit SHA and each regular file's text by its
blob SHA (connection-scoped, bounded, memory-only, like GitHub's). The topics come from the
repository body when it carries a `topics` list (Gitea 1.24.6 does, measured below; the earliest
version that does is not established here); otherwise `…/topics` is read as before. A repository with no head (an empty repository's branch 404s) gets the same single
root-directory read as on GitHub.

| Gitea repository (mocked, `test_sync_request_budget.py`; the "Now" figures are 1 higher when the body carries no `topics`) | Before | Now: first read | Now: unchanged |
|---|---|---|---|
| Typical (README, one workflow; topics in the body) | 9, every cycle | 9: repo, branch, tree, protection, latest release, pulls, CI status, the workflow, the README text (`readme_badges`, #263) | 6: repo, branch, protection, latest release, pulls, CI status |
| Empty (branch 404, root 404) | 68, every cycle | 7: repo, branch, root, protection, latest release, pulls, CI status | 7 |

The same counts were measured against a real Gitea 1.24.6 server by the `gitea-live` CI job
([`scripts/qualify/gitea_request_cost.py`](../scripts/qualify/gitea_request_cost.py), which
fails if an unchanged repository re-reads its tree or files, reaches different
determinations, or if an empty repository is probed path by path): a typical repository cost
8 requests, then 6 unchanged; an empty one 7, its root directory answering 404. That
measurement predates `readme_badges` (#263), which adds one README text read to a first read
(9 in the mocked table above); an unchanged README is still not read again. That job
runs on every pull request against a fresh container, not an operator's instance.

## Repository facts cost nothing extra (spec 018)

The facts that decide where a check applies ([scoring.md](scoring.md#applicability)) are read
off answers the sync already has, so the request counts above are unchanged — the locked
per-endpoint test still passes with the same numbers:

| Fact | Comes from |
|---|---|
| `has_dockerfile` | the tree listing (and the Dockerfile read already made for `pinned_deps`) |
| `has_workflows` | the workflows listing from the tree (Gitea: the `.gitea/workflows` / `.github/workflows` listing) |
| `package_manifest` | the tree listing (`package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `Gemfile`, `composer.json`, `Pipfile` at the root) |
| `publishes_releases` | the `releases/latest` read (404 → false) |
| `org_owned` | `owner.type` in the repository body; on a `304` the previous snapshot's value is kept |
| `public` | the repository body's `visibility` (else its `private` flag; Gitea: `private` and `internal`); `internal` counts as not public; on a `304` the previous snapshot's value is kept |

A fact whose source read is refused, truncated or failed is recorded as undetermined with the
reason; it never triggers a probe of its own.

## The evaluated revision (#222)

The head SHA read above is recorded on the snapshot as `observed_revision`. The agent surface
reports it on findings and fix plans, and `hangar_verify_fix` compares an agent's
`expected_revision` with it (see [agent-mcp.md](agent-mcp.md)). A CI webhook that updates a
snapshot without a fresh read clears the revision (`revision_superseded`) rather than letting
the old SHA vouch for new state. Demo connections report no revision, with the reason.

## Still open

ETags, remembered answers, trees and file texts are still memory-only: a restart pays the
first-read cost once per repository. Everything above is measured against mocked providers. What a real GitHub organization costs
across several unchanged cycles — including whether 304s are in fact free of quota — has not
been measured; that is tracked in #225.
