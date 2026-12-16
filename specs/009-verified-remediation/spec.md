# Feature Specification: Verified Remediation — one failed check from evidence to a provider-verified correction

**Feature Branch**: `009-verified-remediation`

**Created**: 2026-12-16

**Status**: Draft

**Input**: "Before We Announce" prompt 06, *Verify fixes against the provider* (verbatim):

> Specify the lifecycle of one failed check from evidence to verified correction. Show the
> proposed diff or exact settings and side effects before consent. Content changes go to a
> review branch and PR only. Never directly update the default branch, force-push or
> auto-merge. Keep report and deep-link actions usable with read-only access. For live repos
> replace local Mark merged success with provider reconciliation. Keep simulation clearly
> confined to demo data.
>
> Exercise an open PR, closed unmerged PR, merged PR that fails the check, subsequent drift
> and unavailable provider. Record merge evidence separately from a fresh passing evaluation.
> Repeated clicks and retries must reuse an existing PR and preserve user changes. For
> Dependabot security updates disclose that alerts may also be enabled, test partial
> completion, and read back both settings. Prove a real PR on a disposable repo, a correct
> actor and outcome in audit history, and no false pass from local state or a successful
> request alone.

Tracking issue: #203 (remediation PRs write placeholder markdown into LICENSE, SECURITY.md and
config files). Release-ledger claims owned and updated by this spec: `SC-008`,
`README-PR-FIRST`, `README-REMEDIATION-VERIFIED`. New claim: `REMEDIATION-LIFECYCLE`.

Scope header (parent session): the real-provider proof ("a real PR on a disposable repo, a
correct actor and outcome in audit history") needs the owner's provider accounts and is
deferred to ONE follow-up issue. Everything provable hermetically is built and tested here.
Bulk remediation (`services/fleet_remediation.py`, prompt 07) keeps working unchanged except
where the shared single-repo code it calls changes underneath it. The agent fix workflow
(spec 010) and the MCP tools are out of scope.

## Clarifications

### Session 2026-12-16 (unattended; recommended answers auto-accepted)

- Q: What may make a finding pass after a remediation on a LIVE connection?
  → A: Only a provider read evaluated by the check's detector, with no remediation overlay
  (`Determination.verified_pass`). A click, a recorded PR, a successful write request, merge
  evidence alone, or a settings read-back alone never produce a pass. The remediation
  overlay on a live connection may only show in-flight states (`working`, `pending` for an
  open Hangar PR); every other remediation state leaves the snapshot's own determination in
  charge. A legacy `fixed` row on a live connection is converted by migration and, as
  defence in depth, ignored by the overlay loader.
- Q: What replaces "Mark merged" on a live connection?
  → A: **Check with provider** (`POST …/checks/{check_id}/reconcile`). It reads the PR from
  the provider and records *merge evidence* (state `open` / `merged` / `closed`, `merged_at`,
  merge commit) separately from a *verification* (a fresh evaluation of the check after the
  merge: `verified_pass` / `still_failing` / `unknown` / `unavailable`, its time and the
  revision it read). The legacy `POST …/merge` stays as an alias of reconcile so an old
  client can never record a local success.
- Q: What does a demo connection do?
  → A: It keeps the prototype's simulated flow (open PR → mark merged → fixed), served by the
  offline `DemoProvider` only. Every simulated outcome is labelled: the API carries
  `simulated: true`, the evidence and audit text say "simulated", and the button reads
  "Mark merged (simulated)". Simulation is never reachable for a live connection (spec 003
  `provider_for` already enforces demo/live separation).
- Q: When is the fresh evaluation run, and how is it bounded?
  → A: Reconcile reuses the cached snapshot only when it was evaluated **after** the merge
  evidence time (or the settings write) and recorded the revision it read; otherwise it
  performs ONE bounded single-repo read through the same code spec 008's
  `services/verification.py` uses (adapter `interrogate` + the poller's upsert, 60 s timeout,
  no retry). One reconcile per `(connection, repo, check)` at a time.
- Q: What is previewed before consent, and how is consent bound to it?
  → A: `GET …/checks/{check_id}/remediation-preview` returns the exact change: for a PR, the
  path, base branch and the revision it was read at, the review branch name, PR title and
  body, the full proposed content and a unified diff against the current content; for a
  settings change, each setting's current and proposed value; and for both, the side effects
  (e.g. enabling security updates also enables Dependabot alerts and the dependency graph)
  and whether the result is simulated. It carries a `plan_digest`. `POST …/remediate`
  accepts that digest; when present, the server recomputes the plan and refuses with 409
  `plan_changed` if it differs, so the operator consents to exactly what is written.
  The digest is optional so the bulk path (prompt 07) keeps working; the UI always sends it.
- Q: How do repeated clicks and retries behave?
  → A: An open PR from Hangar's review branch is reused (no new branch, commit or PR, no
  duplicate audit). If the review branch exists without an open PR (a closed PR, or a retry
  after a partial failure) and carries commits not on the default branch, it is reused as is:
  a file already on the branch is never overwritten, so user edits are preserved, and a new
  PR is opened from it. If the branch exists but carries nothing new (its PR was merged and
  the finding drifted back), a fresh branch named after the current base revision is used.
  No ref is ever updated, force-updated or deleted, and the default branch is never written.
- Q: What content does each PR-tier check write (#203)?
  → A: Valid, minimal content for the file type, rendered by one provider-neutral module:
  MIT `LICENSE` (owner and year), a Markdown `SECURITY.md` and `CONTRIBUTING.md`, a
  `CODEOWNERS` line assigning the connection owner, a bug-report issue template with YAML
  front matter, a Dependabot `version: 2` config with a weekly `github-actions` update and a
  cooldown at the policy target (GitHub), a Renovate JSON config with `minimumReleaseAge`
  (Gitea), and a `release-please-config.json` (the config only — the detector accepts it
  alone; that it does not by itself produce releases is disclosed as a side effect). The
  cooldown fix edits the existing config in place (inserting `cooldown:` into each Dependabot
  update entry, or merging `minimumReleaseAge` into Renovate JSON) and refuses — with an
  honest error, no PR — when the file cannot be edited safely. The license choice and the
  CODEOWNERS owner are disclosed as side effects to review (owner decision points).
- Q: Dependabot security updates on GitHub?
  → A: The preview discloses that alerts (and the dependency graph) are enabled first because
  GitHub requires them. The apply enables alerts, then security updates, then reads back
  BOTH settings. If the second write fails or either read-back disagrees, the outcome is
  `partial` with each setting's read-back value; nothing is called fixed. The state is
  `applied`; the finding stays as the snapshot says until the verification read.
- Q: What is audited?
  → A: Every attempted correction and reconciliation, success or failure, with the actor from
  the access boundary (forward-auth identity, OIDC subject or `HANGAR_OPERATOR`), the check id
  and a structured `outcome`: `pr_opened`, `pr_reused`, `settings_applied`, `partial`,
  `failed`, `pr_open`, `pr_merged`, `pr_closed`, `verified`, `not_verified`,
  `verification_unavailable`, `provider_unavailable`, `deep_link`, `reported`,
  `simulated`. An idempotent re-click that reuses an open PR records nothing new (FR-015).
- Q: How is drift shown?
  → A: Computed at read time: a remediation recorded `verified` whose check now fails in the
  current snapshot is flagged `drifted`, its fix action is offered again, and its verification
  time and revision remain visible. The poller (spec 006) is not changed.
- Q: Read-only connections?
  → A: Report and deep-link stay available and audited exactly as today; a write request
  collapses to the deep-link (403 with `deep_link_url`). Preview on a read-only connection
  returns the deep-link plan without any provider write capability. Reconcile is available
  wherever a Hangar PR was recorded, because it only reads.
- Q: Provider unavailable?
  → A: Remediate fails with 502 and an audited `failed` outcome; reconcile records
  `provider_unavailable` (PR read) or `verification_unavailable` (fresh read), keeps every
  earlier evidence field as it was, and never changes the finding.

## User Scenarios & Testing *(mandatory)*

### User Story 1 — A live fix counts only when the provider says so (Priority: P1)

An operator opens a fix PR for a failing check on a live connection, later clicks **Check
with provider**. Hangar reads the PR, records whether it merged, then evaluates the check
afresh. The finding passes only if that fresh evaluation passes.

**Why this priority**: It is the honest-state core: today one click records a pass.

**Independent Test**: With a respx-mocked GitHub and a live connection, open a PR, then
reconcile under each provider answer and assert the stored evidence, the finding's
determination and the audit rows.

**Acceptance Scenarios**:

1. **Given** an open Hangar PR, **When** the operator reconciles and the provider reports it
   open, **Then** the finding stays `pending`, merge evidence is `open`, nothing is verified,
   and an audit row records outcome `pr_open`.
2. **Given** the PR was closed without merging, **When** reconciled, **Then** the state is
   `pr_closed`, the finding shows the snapshot's `fail`, the fix action is offered again, and
   the audit outcome is `pr_closed`.
3. **Given** the PR merged but the check still fails in the fresh read, **When** reconciled,
   **Then** merge evidence (`merged`, time, merge commit) is stored, the verification is
   `still_failing` with the revision read, the finding is `fail`, and the audit has
   `pr_merged` then `not_verified`.
4. **Given** the PR merged and the fresh read passes, **When** reconciled, **Then** the state
   is `verified`, the finding is `verified_pass` (never `remediated`), and the audit has
   `pr_merged` then `verified`.
5. **Given** a verified fix, **When** a later poll evaluates the check as failing, **Then** the
   finding is `fail`, the remediation is flagged `drifted`, and the fix action is offered.
6. **Given** the provider is down, **When** reconciled, **Then** nothing changes except the
   attempt time and error, the finding keeps its determination, and the audit outcome is
   `provider_unavailable`.
7. **Given** the legacy `POST …/merge` on a live connection, **Then** it performs the same
   reconciliation and never records a pass from the click.

### User Story 2 — See exactly what will change before consenting (Priority: P1)

Before opening a PR or changing a setting, the operator sees the exact file content and diff,
or each setting's current and proposed value, with the side effects.

**Independent Test**: Preview each PR-tier check against mocked current content; apply with
the returned digest; assert the committed content equals the preview; change the base and
assert 409 `plan_changed`.

**Acceptance Scenarios**:

1. **Given** a failing `security_md`, **When** previewed, **Then** the response names the path,
   base branch and revision, review branch, title, full content, a unified diff, side effects,
   and a digest.
2. **Given** a preview digest, **When** the default branch changed before apply, **Then** the
   apply is refused with 409 `plan_changed` and nothing is written.
3. **Given** Dependabot security updates, **When** previewed, **Then** it discloses that
   alerts and the dependency graph may also be enabled.
4. **Given** a demo connection, **When** previewed, **Then** the plan is marked
   `simulated: true` and makes no network call.

### User Story 3 — Retries never duplicate work or destroy edits (Priority: P1)

**Acceptance Scenarios**:

1. **Given** an open Hangar PR, **When** the operator clicks again, **Then** the same PR is
   returned, no branch, commit or PR is created and no audit row is added.
2. **Given** the review branch exists with a user's commit but its PR was closed, **When**
   remediated again, **Then** the branch is reused, the user's file is not overwritten and a
   new PR is opened from it.
3. **Given** the review branch exists and is fully merged (drift), **When** remediated again,
   **Then** a new branch named after the base revision is used.
4. **Given** any of the above, **Then** no call updates, force-updates or deletes a ref and
   none targets the default branch.

### User Story 4 — Valid content for every PR-tier check (Priority: P1, #203)

**Acceptance Scenarios**:

1. Every generated file parses as its format (YAML, JSON, Markdown with front matter) and the
   adapter's own detector evaluates the result as passing for the right reason.
2. The cooldown fix inserts a cooldown into the existing config and keeps every other line;
   an unparseable config is refused without a PR and the failure is audited.
3. Gitea's contributing fix writes a path its detector reads.

### User Story 5 — Settings changes are read back (Priority: P2)

**Acceptance Scenarios**:

1. **Given** security updates are applied, **Then** both settings are read back and recorded.
2. **Given** alerts enabled but the security-updates write fails, **Then** the outcome is
   `partial` with each read-back value, audited, and nothing is called fixed.
3. **Given** the writes succeed, **Then** the finding stays as the snapshot says until a fresh
   evaluation passes.

### User Story 6 — Read-only and demo stay honest (Priority: P2)

1. Report and deep-link work on a read-only connection and are audited.
2. A demo connection's simulated outcomes are labelled `simulated` everywhere.

### Edge Cases

- Reconcile with no recorded PR → 409, nothing recorded.
- Two concurrent reconciles of the same check → the second waits; one provider read.
- The fresh read returns no snapshot → verification `unknown`, state unchanged.
- The check is suppressed after the merge → verification `suppressed`, not a pass.
- The PR merged and later the base advanced → verification records the revision it read.
- A live connection without a usable credential → 409/502 with the credential error; nothing
  is simulated.
- Provider isolation drill (spec 007) → live remediation and reconcile are refused.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: On a live connection, no remediation state may produce a passing determination;
  only a fresh, overlay-free provider evaluation may (Constitution VIII).
- **FR-002**: The remediation overlay maps `working` → `working` and `pr_open` → `pending` on
  every connection, and `fixed` → `remediated` only on a demo connection, labelled simulated.
- **FR-003**: Reconcile reads the PR from the provider and records merge evidence
  (`pr_state`, `merged_at`, `merge_commit_sha`, `pr_checked_at`) separately from verification
  (`verification`, `verified_at`, `verified_revision`).
- **FR-004**: After merge evidence (or a settings write), reconcile evaluates the check from a
  snapshot evaluated after that evidence, performing one bounded fresh read when needed.
- **FR-005**: The legacy merge endpoint reconciles on live connections.
- **FR-006**: Preview returns the exact change, side effects, `simulated` and a digest; apply
  with a stale digest is refused with 409 `plan_changed`.
- **FR-007**: Content corrections are written only to a review branch and delivered as a PR;
  no ref update, force-push, auto-merge or default-branch write exists anywhere.
- **FR-008**: Retries reuse an open PR; a reusable review branch is reused without
  overwriting files already on it; a spent branch is replaced by a revision-named branch.
- **FR-009**: Each PR-tier check writes valid minimal content for its format, and the
  adapter's detector passes it for the right reason (#203).
- **FR-010**: Dependabot security updates: disclose the alerts side effect; enable alerts then
  updates; read back both; report `partial` on incomplete completion.
- **FR-011**: Every correction attempt and reconciliation is audited with actor, check id and
  a structured outcome, including failures; idempotent re-clicks add nothing.
- **FR-012**: Drift is flagged at read time and the fix action is offered again.
- **FR-013**: Report and deep-link work with read-only access; writes collapse to deep-link.
- **FR-014**: Provider unavailability never changes recorded evidence or the finding.
- **FR-015**: Repo detail exposes a structured `remediation` object per check (state, PR,
  merge evidence, verification, drift, simulated, available actions) — the UI never parses
  display strings.
- **FR-016**: Bulk remediation keeps working; a settings result is reported as `applied`, not
  `fixed`, on live connections.

### Key Entities

- **Remediation record** (existing `remediations` row, extended): state, PR, merge evidence,
  verification, simulated flag, read-back.
- **Correction plan** (not stored): the exact proposed change and its digest.
- **Audit entry** (existing, extended): actor, check id, structured outcome.

## Success Criteria *(mandatory)*

- **SC-001**: In tests covering open, closed-unmerged, merged-failing, merged-passing, drift and
  provider-down, a live finding is `verified_pass` only in the merged-passing case.
- **SC-002**: No test path — click, write success, merge evidence, read-back — yields a pass on
  a live connection without a fresh passing evaluation.
- **SC-003**: 100% of generated files parse as their format and pass their adapter's detector.
- **SC-004**: Re-clicking any correction any number of times creates at most one PR and never
  overwrites a file already on the review branch.
- **SC-005**: Every attempt (success or failure) has exactly one audit row with actor and
  outcome; reconciliation adds one row per event.
- **SC-006**: Real-provider proof on a disposable repository is recorded by the owner (follow-up
  issue); until then the affected ledger claims stay below `verified`.

## Assumptions

- GitHub and Gitea report a PR's merged state, merge time and merge commit.
- A merge commit SHA is evidence of merge, not of the check passing.
- MIT is an acceptable default license to PROPOSE; the operator reviews the PR (decision point).
