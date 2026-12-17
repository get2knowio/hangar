# Feature Specification: Go/No-Go Rehearsal — a frozen candidate, a rehearsed operator journey, a signed decision and a watched launch

**Feature Branch**: `017-go-no-go-rehearsal`

**Created**: 2026-12-16

**Status**: Draft

**Input**: "Before We Announce" prompt 13, *Go/no-go rehearsal* (verbatim):

> Specify a go/no-go rehearsal for a first-time self-hoster and an upgrading operator. Freeze the
> candidate digest, docs and announcement revision. Use an authorized test fleet. Run clean
> install, protected access, scoped sync, stale-data recovery, score explanation, one reviewed
> PR, verified pass, audit review, backup restore and upgrade. Repeat optional paths for every
> supported claim. Record timings, sanitized artifacts, tester feedback and failures. Fix
> blockers, rerun affected checks on the final digest and remove unsupported promises from every
> surface.
>
> Produce a signed-off decision record with owner, scope, unresolved risks, public links and a
> rollback drill. Separate permission to promote the image from permission to announce it. Verify
> the publicly reachable digest and quickstart after promotion and before posting. Assign
> first-day and first-week coverage for install failures, provider errors, incorrect writes and
> security reports. Define when to pause outreach, warn operators, withdraw a release or publish
> recovery guidance. Stop at the recommendation until the owner explicitly approves publication.

**Scope rule for this run** (from the maintainer): build and prove everything that can be built
and proven without the owner. Three things stay the owner's and are filed as ONE owner issue,
with every ledger row that depends on them kept `unverified`: (a) the rehearsal against the
**final release digest** with an **authorized real fleet**; (b) **testers**; (c) **sign-off and
approval to publish** (promote, then announce). Nothing this spec builds may publish, promote,
tag, sign or announce anything; it stops at a recommendation.

## Clarifications

### Session 2026-12-16 (unattended; recommended answers auto-accepted)

- Q: What is the "authorized test fleet" for the automated rehearsal, given that the owner's real
  GitHub fleet is owner-held? → A: A **disposable, real Gitea 1.24.6 server** that the rehearsal
  starts on the CI runner and provisions itself (one organization, three repositories created for
  the run, one token scoped to that organization's repositories). It is real provider software
  reached over HTTP through Hangar's own Gitea adapter — nothing is mocked — and it belongs to
  the run, so the run is authorized to write to it. The same pinned version is already the
  read-only qualification target (spec 013, `gitea-live.yml`). The owner's real fleet run at the
  final digest stays owner-held.
- Q: The prompt asks for "one reviewed PR" and a "verified pass"; the demo provider records a
  simulated merge as `fixed` and never `verified` (spec 009). Which provider carries them? → A:
  The disposable Gitea fleet. Hangar opens a real pull request there from the reviewed preview
  (`plan_digest`), the rehearsal's reviewer account merges it on the server, and "Check with
  provider" must then record `verified` from a fresh read. The demo provider is still exercised by
  the clean-install journey, where every simulated result must stay labelled simulated.
- Q: Who "reviews" the PR in an unattended run? → A: The rehearsal asserts what a reviewer checks
  before merging — the opened PR's head branch, base branch and file content equal the preview the
  operator approved, and the default branch did not move — then merges as the fleet's reviewer
  account. A human reviewer's judgement is tester feedback (owner-held).
- Q: What may the automation recommend? → A: One of `no-go` (an automated step failed, or a
  required report is missing), `hold` (every automated step passed, but owner-held evidence,
  unverified gating claims, unsupported promises or missing tester feedback remain) or
  `ready-for-owner-decision` (nothing automatable is open). It never outputs `go`. Only the
  owner's decision record, with explicit approvals, can authorize publication.
- Q: How are promote and announce kept separate? → A: The decision record has two independent
  approval tables. `check-decision` refuses an announce approval unless the promote approval
  exists for the same digest, a post-promotion public verification of that digest passed and is
  recorded, every coverage area has a first-day and a first-week assignee, and no unsupported
  promise remains on the announcement surface.
- Q: "Repeat optional paths for every supported claim" — which paths? → A: Every claimed platform
  in `deploy/platforms.json` gets its own rehearsal leg on native hardware (as spec 005 requires
  for publication), and every support-matrix row classified `supported` in the ledger must be
  rehearsed against a real provider at the final digest. Today no row is `supported`, so the
  record lists the experimental and deferred rows as **not promised** and the announcement may not
  promise them; a future `supported` row is owner-held until its real-provider run is recorded.
- Q: Where does the announcement live, and what is an "unsupported promise"? → A: A draft at
  `docs/release/announcement-draft.md`, never posted by this spec. Every promise in it carries a
  `<!-- claim: ID -->` marker naming its ledger claim. A promise is **unsupported** when its claim
  is missing from the ledger or is not `verified`. The same check runs over any other surface that
  carries markers. Removing a promise is a text edit by the maintainer, not an automated rewrite.
- Q: Does the rehearsal workflow gate pull requests? → A: No new required check. It runs on
  pull requests and `main` (so regressions are visible) and by `workflow_dispatch` with a frozen
  pushed image reference (the final-digest run). A failed automated step fails the job; the
  recommendation itself never fails the job.
- Q: How are timings, artifacts and failures recorded? → A: Each component report already records
  per-step timings (journey, recovery rehearsal); the operator rehearsal records the same shape.
  The aggregated record keeps every step's elapsed seconds, outcome, error text and artifact name,
  and a secret scan refuses any report or log that contains a generated secret.
- Q: What does "rerun affected checks on the final digest" mean operationally? → A: The runbook
  maps each kind of change (image, docs, quickstart files, announcement, ledger) to the rehearsal
  steps it invalidates, and the record refuses to aggregate component reports whose image or
  revision differs from the frozen inputs. A changed digest invalidates every packaged step.

## User Scenarios & Testing *(mandatory)*

### User Story 1 — Freeze the candidate and rehearse the whole operator journey on it (Priority: P1)

A maintainer picks a candidate image and freezes it together with the docs, quickstart and
announcement revisions. One run then rehearses, on that image, what a first-time self-hoster and
an upgrading operator do: clean install from the quickstart, protected access, a scoped sync,
recovery from stale data, an explained score, one reviewed PR, a verified pass, an audit review,
backup restore and upgrade — once per claimed platform.

**Why this priority**: Without a single frozen, rehearsed candidate there is nothing to decide on.

**Independent Test**: Run the workflow on a pull request. Each platform leg builds the image,
freezes inputs, runs the three component rehearsals, and uploads their reports. Every step passes
or the leg fails naming the step.

**Acceptance Scenarios**:

1. **Given** a built or pulled image, **When** the rehearsal freezes inputs, **Then** the record
   names the image reference and its digest or image ID, the git revision, and the git object ids
   of the docs tree, the quickstart guide, the two quickstart Compose files, the announcement draft
   and the ledger.
2. **Given** the image and a disposable Gitea fleet, **When** the operator rehearsal runs,
   **Then** protected access refuses a request with no proxy secret, a wrong secret and a wrong
   user, and admits the configured user; a scoped connection observes exactly the selected
   repositories; an outage of the provider keeps the last good snapshot, names the failure and
   flags it stale, and the next sync after recovery is fresh; the score's counts reconcile with the
   per-check statuses; a reviewed PR is opened from the approved preview without moving the
   default branch and a repeat is idempotent; after the merge a fresh read records `verified`; and
   the audit log holds exactly one entry for each action, attributed to the operator.
3. **Given** the same image, **When** the clean-install journey and the recovery rehearsal run,
   **Then** they pass as specified by specs 014 and 007, unchanged.
4. **Given** any step fails, **When** the leg ends, **Then** it exits non-zero, the report names
   the failing step and error, and all containers, networks and volumes it created are removed.

---

### User Story 2 — An honest record and a recommendation that stops short of go (Priority: P1)

The maintainer gets one go/no-go record per run: frozen inputs, every step with its timing,
outcome and artifact, failures, unresolved risks drawn from the ledger, unsupported promises,
owner-held items, and a recommendation that can only be `no-go`, `hold` or
`ready-for-owner-decision`.

**Independent Test**: Unit tests feed recorded component reports and a ledger to `record` and
assert the recommendation for each case; the CI record job publishes the record as an artifact
and job summary.

**Acceptance Scenarios**:

1. **Given** a failed or missing component report, **Then** the recommendation is `no-go` and the
   record names what failed or is missing.
2. **Given** a component report for a different image or revision than the frozen inputs,
   **Then** the record refuses it (`no-go`, "report is not for the frozen candidate").
3. **Given** all automated steps pass but gating claims are unverified or owner-held items are
   open, **Then** the recommendation is `hold` and lists each.
4. **Given** nothing automatable is open, **Then** the recommendation is
   `ready-for-owner-decision` and never `go`.

---

### User Story 3 — A decision record with separate promote and announce approvals (Priority: P1)

The owner fills a decision record from a template: owner, scope, unresolved risks with
mitigations, public links, rollback drill, tester feedback, first-day and first-week coverage, the
recommendation it responds to, and two separate approvals. A checker validates it.

**Independent Test**: Unit tests over the shipped template (valid, not approved) and over
malformed records (missing fields, announce without promote, digest mismatch, unassigned
coverage, unsupported promises at announce time).

**Acceptance Scenarios**:

1. **Given** the template as shipped, **When** checked, **Then** it is structurally valid and
   reports "promote: not approved; announce: not approved".
2. **Given** an announce approval with no promote approval, or for another digest, or without a
   passed post-promotion verification of that digest, **Then** the check fails naming the rule.
3. **Given** a promote approval, **Then** it must name the approver, a date, the exact digest and
   the recommendation it overrides or accepts; an approval of a `no-go` recommendation is refused.
4. **Given** a rollback drill, **Then** it must name the date, the from and to digests, the result
   and its evidence; a decision record without one cannot carry a promote approval.

---

### User Story 4 — Verify what the public can reach, after promotion and before posting (Priority: P1)

After the owner promotes, a maintainer runs one read-only command that confirms the public
version tag resolves to the approved digest on every claimed platform and that the published
quickstart files at the release tag are byte-identical to the frozen, rehearsed ones and pin the
released version. Its JSON output is what the announce approval cites.

**Independent Test**: Unit tests against a fake registry and fake raw-file fetcher for match,
mismatch, missing platform, unpinned version, changed guide and network failure.

**Acceptance Scenarios**:

1. **Given** the tag resolves to the approved digest with every claimed platform, and the four
   quickstart files at the tag match the frozen blob ids, **Then** exit 0 with a `verified` record.
2. **Given** any mismatch, **Then** exit 1 naming it; **given** a network or registry error,
   exit 3; it never writes to the registry and never reads a credential.

---

### User Story 5 — Watch the launch: coverage and triggers (Priority: P2)

The runbook assigns first-day and first-week coverage areas (install failures, provider errors,
incorrect writes, security reports) to roles the owner fills in the decision record, with
channels and response windows, and defines exactly when to pause outreach, warn operators,
withdraw a release or publish recovery guidance, and what each action is.

**Independent Test**: The decision-record checker refuses an announce approval while any of the
four areas lacks a first-day and a first-week assignee; the runbook's trigger table is checked by a
unit test to name all four actions and all four areas.

---

### Edge Cases

- The image under test is a local build with no registry digest: the record says so ("local
  build; image ID …, not a release digest") and the recommendation cannot be
  `ready-for-owner-decision` for publication purposes — a pushed digest is required (`hold`).
- Docker, the Gitea image or the previous release cannot be pulled: the leg fails at `setup`,
  naming it; nothing is recorded as passed.
- The provider outage does not surface (the sync still reports `ok`): the stale-data step fails;
  it never waits forever (bounded polls).
- The ledger cannot be read or fails `check`: the record is `no-go`.
- An announcement marker names an unknown claim: that promise is unsupported.
- A secret generated by the run appears in any report or log: the run fails
  (`artifacts-secret-free`).

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001** `go_no_go.py freeze` MUST record the frozen inputs: image reference; registry digest
  when the image came from a registry, else the local image ID marked as not a release digest;
  git revision; git object ids of `docs/`, `docs/quickstart.md`,
  `deploy/quickstart/compose.yaml`, `deploy/quickstart/demo.compose.yaml`,
  `docs/release/announcement-draft.md` and `docs/release/ledger.toml` at that revision.
- **FR-002** An operator rehearsal (`scripts/release/operator_rehearsal.py`) MUST run against the
  packaged image and a disposable real Gitea server it provisions, publishing only on
  `127.0.0.1`, and MUST cover, in order: `setup`, `protected-access`, `scoped-sync`,
  `score-explanation`, `stale-data-recovery`, `reviewed-pr`, `verified-pass`, `audit-review`,
  `artifacts-secret-free`, with the assertions listed in contracts/operator-rehearsal.md.
- **FR-003** The clean install MUST reuse `scripts/quickstart/run_journey.py` (spec 014) and the
  backup restore and upgrade MUST reuse `scripts/ops/rehearse.py` (spec 007), unchanged in what
  they assert.
- **FR-004** Each rehearsal leg MUST run per claimed platform in `deploy/platforms.json`, on its
  native runner, and the workflow MUST hold `contents: read` only, use no secret, push nothing and
  call no promotion, signing or release step.
- **FR-005** `go_no_go.py record` MUST aggregate the frozen inputs and component reports into
  `go-no-go-record.json` and `.md` with, per step: name, component, platform, outcome, elapsed
  seconds, error, artifact; plus failures, unresolved risks (every gating claim in the adopted
  ledger decision that is not `verified`), unsupported promises, owner-held items, optional paths
  (claimed platforms rehearsed; matrix rows by classification), and a recommendation in
  {`no-go`, `hold`, `ready-for-owner-decision`}.
- **FR-006** `record` MUST refuse (as `no-go`) a component report whose image or revision differs
  from the frozen inputs, and a missing component report or missing step.
- **FR-007** `go_no_go.py promises` MUST list every `<!-- claim: ID -->` marker on the given
  surfaces whose claim is unknown or not `verified`, and exit 1 when any is found.
- **FR-008** A decision-record template (`docs/release/decision-record.template.toml`) MUST carry:
  owner, candidate (frozen inputs and digest), recommendation responded to, scope (included,
  excluded), unresolved risks (risk, owner, mitigation, accepted-by), public links, rollback drill,
  tester feedback entries, coverage (area × first-day/first-week assignee, channel, response
  window), post-promotion verification, and separate `approvals.promote` and `approvals.announce`.
- **FR-009** `go_no_go.py check-decision` MUST validate a decision record and enforce: an approval
  names approver, date, digest and statement; any approval requires at least one tester entry, no
  blocking tester report and every risk accepted; promote requires a passing rollback drill and a
  recommendation other than `no-go`; announce requires promote for the same digest, a passed
  post-promotion verification for that digest, every coverage area assigned for both windows, zero
  unsupported promises recorded and every public link filled; the template as shipped is valid and
  unapproved.
- **FR-010** `go_no_go.py verify-public` MUST, anonymously and read-only, confirm the version tag
  resolves to the approved digest, that the index lists every claimed platform, and that the
  quickstart guide and Compose files at the release tag match the frozen blob ids and pin the
  version; exit 0 verified, 1 mismatch, 2 bad input, 3 network/registry error.
- **FR-011** The runbook (`docs/release/go-no-go.md`) MUST describe: freezing; each rehearsal step
  with what automation proves and what stays the owner's; optional paths; recording timings,
  sanitized artifacts, tester feedback and failures; the rerun map for blockers; removing
  unsupported promises; the decision record; promote then verify then announce; coverage; and the
  pause / warn / withdraw / recovery-guidance triggers and actions.
- **FR-012** Nothing in this spec may publish, promote, tag, sign, or announce. No command it adds
  writes to a registry, creates a release or tag, or posts anywhere.
- **FR-013** Every report and log the rehearsal uploads MUST be free of the secrets it generated
  (keys, proxy secret, provider tokens, passwords), enforced by a scan step that fails the run.
- **FR-014** The ledger MUST gain claims for the rehearsal, the decision record, the public
  verification, the coverage plan and the announcement surface; claims that need the owner stay
  `unverified` with the owner issue as follow-up.

### Key Entities

- **Frozen inputs** — image ref, digest or image ID, revision, object ids of the frozen documents.
- **Step result** — component, platform, step, outcome, elapsed seconds, error, artifact.
- **Go/no-go record** — frozen inputs, step results, failures, risks, unsupported promises,
  owner-held items, optional paths, recommendation.
- **Decision record** — the owner's TOML document (template) with separate approvals.
- **Public verification** — tag, digest, platforms, quickstart blob comparisons, result.

## Success Criteria *(mandatory)*

- **SC-001** On a pull request, every claimed platform's leg runs the ten named operator-journey
  steps against the built image and passes, with per-step timings in the uploaded record.
- **SC-002** The recommendation is never `go`; with today's ledger it is `hold`, listing the
  unverified gating claims and the owner-held items.
- **SC-003** The shipped decision-record template validates as "not approved", and every approval
  rule is pinned by a unit test that fails when the rule is removed.
- **SC-004** `verify-public` decides match/mismatch/network-error correctly in unit tests and
  makes no write request (asserted).
- **SC-005** No uploaded artifact contains a secret the run generated.

## Assumptions

- GitHub-hosted runners have Docker and can pull `gitea/gitea:1.24.6` and the previous release
  anonymously, as `gitea-live.yml` and `image.yml` already do.
- The quickstart journey and the recovery rehearsal keep their own contracts; this spec composes
  them and does not change what they assert.
- `ready-for-owner-decision` requires a pushed digest; a pull-request build is always at most
  `hold`.
- The real-fleet rehearsal at the final digest, testers, sign-off and both approvals are the
  owner's and tracked in one owner issue.
