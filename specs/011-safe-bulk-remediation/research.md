# Research: Safe Bulk Remediation (spec 011)

## D1 — Plan is a durable run, confirmed by id

**Decision**: `POST /checks/{check}/bulk-plans` creates a `bulk_runs` row (`planned`) and its
`bulk_targets`. `POST /bulk-runs/{id}/confirm` is the consent.
**Rationale**: Consent must bind to exactly what was shown; a client-resent target list could
differ from what was reviewed. The id binds it server-side.
**Alternatives**: Client sends targets + digests on confirm (rejected: the server would have to
trust the client's list; frozen selection would be advisory).

## D2 — Reuse spec 009 per target, with the frozen digest

**Decision**: Planning calls `RemediationService.preview`; execution calls
`RemediationService.remediate(..., plan_digest=frozen)`. Bulk adds no provider calls of its own.
**Rationale**: Every spec 009 guarantee (review branch, PR reuse, no ref update, audited attempt,
`plan_changed`) then holds per target with no duplicate logic.

## D3 — Exclusion reasons are an enum, decided at plan time

**Decision**: `suppressed`, `not_failing`, `in_flight`, `read_only`, `pr_already_open`,
`credential_unavailable`, `preview_failed`, `quota_reserve`, `not_found`, `over_limit`.
`read_only` is an exclusion (with the deep link), not an audited deep-link "action" — a bulk
run changes things; opening a page is not a change.
**Rationale**: Structured codes drive UI logic (Constitution VII); free-text detail is display.

## D4 — Revalidation order at execution

Connection → repo → credential → local write grant → cached current determination → spec 009
provider plan + digest. Cheap local checks first so a revoked grant never costs a provider call;
the provider read is the last gate before the write.

## D5 — Outcome mapping from spec 009

| spec 009 result | state / outcome |
|---|---|
| `idempotent_hit` | succeeded / `pr_already_open` |
| (pre-check) cached determination `pending`: a Hangar PR is recorded open | succeeded / `pr_already_open`, no provider call |
| (pre-check) cached determination `working`: another correction is mid-write | skipped / `in_flight`, no provider call |
| `pr_opened` / `pr_reused` | succeeded / same |
| `settings_applied` | succeeded / `settings_applied` |
| `partial` | failed / `partial` (retry re-applies; enabling is idempotent) |
| `simulated` | succeeded / `simulated` |
| `PlanChanged` | skipped / `plan_changed` |
| `ReadOnlyCollapse` | skipped / `read_only` |
| `CorrectionFailed` cause `ProviderRateLimited` | failed / `rate_limited` (defers the connection) |
| cause timeout (`httpx.TimeoutException`, `TimeoutError`) | failed / `timeout` |
| `credential_rejected` (the provider refused the credential itself: 401 or a refused App token mint; #256) | failed / `credential_rejected` (connection marked rejected; defers the connection) |
| cause HTTP 403 (401 before #256) | failed / `permission_denied` |
| `unsafe` | skipped / `content_unsafe` |
| other | failed / `provider_error` |

The cause is read from the exception chain (`__cause__`) and the response status attribute —
never by parsing the display text.

## D6 — Concurrency and quota

One run per instance (simple global bound; also prevents two runs racing on one target). Per
connection serial (GitHub: "make requests for a single user or client ID serially").
`HANGAR_BULK_CONCURRENCY` connections in parallel (default 2, 1–8). Quota floor = half the
poller's reserve, so the poller's reserve keeps at least half for single-repo actions and agent
verification; a run never pushes a connection under it.
**Alternatives**: Token bucket per connection (rejected: the provider already reports the exact
remaining quota; a local bucket would be a guess).

## D7 — Background execution with a lease

An `asyncio` task per confirmed run, registered in-process. The run row carries `lease_owner`
(a per-process token) and `lease_until` (now + 300 s, renewed before each target). A run in
`running`/`cancelling` is `interrupted` when it is not active in this process and its lease
holder is this process (task gone) or the lease has expired. Shutdown cancels the tasks, so a
redeploy behaves exactly like a crash. No automatic resume (Constitution II: a person acts).

## D8 — Timeout after acceptance

Recorded honestly as `timeout`. Retry relies on spec 009: the open PR on `hangar/<check>` is
found (`idempotent_hit`), so no second PR. Because spec 009 records no audit row on an
idempotent hit, and the earlier attempt's row says "Failed", bulk writes one `pr_open` audit row
("found open after an earlier attempt failed") so the trail names the PR that exists.

## D9 — Durable history, counts from rows

`bulk_targets` keeps `connection_id` and `connection_label` (snapshot), no FK. Counts are a
`GROUP BY state` per read. Removing a connection removes nothing from history; a pending target
of a removed connection is skipped `connection_removed` at execution.

## D10 — Redaction

`logging_redaction.redact_text` (configured + every decrypted secret) plus URL-userinfo
stripping, bounded to 240 characters, for every stored bulk detail; spec 009's `_audit` applies
the same to its `result` text (a provider error message echoing a token would otherwise be
stored in the audit log).

## D11 — Remove the unplanned batch endpoint

Keeping `remediate-batch` would leave a write path that bypasses the frozen plan, the
revalidation and the bounds — a second, weaker door.

## D12 — Fallback switch

`HANGAR_BULK_WRITES` (bool, default true). False: planning works, confirm/resume/retry → 409
`bulk_writes_disabled`. Only restricts. Default left `true` because every guarantee is proven
hermetically; the owner decides whether the beta ships with it `false` until real-provider proof.

## D13 — Plan TTL and cap

Confirm within 60 minutes (409 `plan_expired`); ≤ 100 targets (rest `over_limit`). Both are
constants, not settings (YAGNI); the digest check already protects against content drift, the TTL
keeps "what you reviewed" recent.

## D14 — Hermetic mixed batch

Driven through the HTTP API against LIVE connections and the real GitHub adapter, with the
stateful respx fakes from spec 009 (`remediation_fakes.FakeGitHub`), extended to refuse a second
open PR for the same head (as GitHub does), to time out after accepting a PR, and to answer 401
once a grant is revoked.
