# Feature Specification: Explainable Scores

**Feature Branch**: `004-explainable-scores`

**Created**: 2026-12-15

**Status**: Draft

**Input**: "Before We Announce" prompt **05: Make every score explainable** (Notion page `437acfdc54e881ddac68f57200c4dda2`; the prompt text in the run brief is authoritative):

> Specify how an operator traces each score from Overview through Scorecard and Repo Detail to catalog evidence. Inventory every check by ID, provider, observation, required grant, fallback and available action. Distinguish failed, unavailable, missing permission, stale, suppressed, pending and verified pass. Explain the numerator, denominator and coverage. Resolve the all-suppressed repo returning 100 and the empty fleet returning 0 so neither implies a measured result. Document `.hangar.json` validation, reasons and re-evaluation after removal.
>
> Build a hand-calculated fixture shared across API and UI with mixed providers, unknowns, an override and an open fix. Prove totals agree and match the fixture before and after refresh. Treat dependency review workflow presence, dependency graph, alerts and security updates as separate facts. Resolve #110 with reliable evidence or explicitly document the blind spot. Generate or check catalog counts and links against the registry so a new definition cannot silently invalidate the docs.
>
> Reference pointers: `backend/src/hangar/domain/policy.py`, `backend/src/hangar/services/scorecard.py`, issue #110.

Also in scope (assigned by the release-qualification run, spec 002): issue **#204**. `effective_status` falls through to **pass** for any check ID an adapter never reports, so a check that exists only as data fabricates a pass. Release-ledger claims owned here: SC-002, SC-005, README-HONEST-UNKNOWN, README-CATALOG-COUNT, README-TIERS-DEGRADE, README-HANGAR-JSON.

## Clarifications

### Session 2026-12-15 (unattended run; recommended answers auto-accepted)

- Q: How should the snapshot tell "evaluated and passing" apart from "never evaluated" (#204)? → A: Each provider snapshot records the set of check IDs its detector **evaluated** in that interrogation, plus a structured **reason** for every `unknown`. A check in neither `fails`, `unknowns` nor `evaluated` is `unknown` with reason `not_evaluated`. Nothing passes by omission.
- Q: What happens to snapshots stored before this change (no evaluated set)? → A: They are treated as evaluating nothing. Every check that is not a recorded fail or unknown shows `unknown` / `not_evaluated` ("awaiting re-evaluation") until the next sync rewrites the snapshot. No backfill, because a backfill could only guess.
- Q: Which unknown reasons are distinguished? → A: `missing_permission` (the connection lacks the capability or got a 403), `unavailable` (the provider platform has no such feature), `undeterminable` (the read succeeded but its answer cannot decide the check, e.g. a truncated tree or no CI runs), and `not_evaluated` (no detector reported the check). Each has its own evidence text; "Insufficient scope on this connection" is now used only for `missing_permission`.
- Q: What is "stale"? → A: A property of the repo's snapshot, not a status. A snapshot is stale when `last_evaluated_at` is absent or older than the existing `stale_after_seconds` setting. Staleness is shown beside the score and on each finding, but it does not change the score.
- Q: "Pending" versus "verified pass": does a remediation the operator marked merged count as a pass? → A: It still counts toward the numerator (today's behavior; spec 06 owns "Mark merged"). It is exposed as a distinct determination, `remediated`, never as `verified_pass`, so the score breakdown can show it separately and spec 06 can change how it counts without a model change. An open fix PR stays `pending`, and an in-flight request stays `working`. Neither is a pass.
- Q: Does `unknown` count in the denominator? → A: Yes, unchanged. The denominator is every enabled, non-suppressed check, so an unknown lowers the figure. Coverage is reported beside it: the share of the denominator that holds a determination.
- Q: When is a score "not measured"? → A: A repo is measured only when at least one scored check has a determination (verified pass, remediated, pending, working or fail). An all-suppressed repo, a repo whose every scored check is unknown, and a repo whose policy enables no check are **not measured**: their score is `null` with a structured reason, never 100 or 0. Fleet compliance is the mean over measured repos only, and `null` when none is measured, including an empty fleet.
- Q: Where does the per-provider check inventory live? → A: Each provider adapter declares, as data inside its own module, one observation per catalog check: what it reads, the capability needed, and the fallback. A generator renders `docs/checks.md` from the catalog and the adapters, and a test fails when the committed file differs or an adapter omits a catalog check. The catalog API also exposes the observations, so the Catalog page can show them.
- Q: How is the README catalog count kept honest? → A: A test ties every "N checks" mention in the README and the `app_flow.py` docstring to `len(CATALOG)`, requires one README table row per catalog label, and keeps the existing doc_url mirror check. Only the count lines and the one relabelled row change.
- Q: #110 (dependency graph): implement a check or document the blind spot? → A: Document the blind spot. This environment has no real GitHub credential, so no reliable evidence of the dependency-graph endpoints' behavior can be gathered, and a detector built on an unverified response mapping would risk a fabricated fail or pass. The `dep_review` check is relabelled "Dependency review workflow present" and its pass evidence states that dependency-graph enablement is not verified. The gap is documented in `docs/checks.md` and `docs/scoring.md`. #110 stays open.
- Q: Which provider owns the "separate facts" for dependencies? → A: Four separate facts: workflow presence (`dep_review`), dependency graph (blind spot, #110), alerts (`dependabot_alerts`) and security updates (`dependabot_security_updates`). Each has its own observation row, and none is inferred from another.
- Q: What is the shared fixture? → A: A JSON file committed under `backend/tests/fixtures/explainable_scores.json`. It holds the input snapshots (two GitHub connections and a Gitea connection, plus unknowns of each reason, a `.hangar.json` override, an open fix PR and a remediated fix) and the hand-calculated expected per-repo and fleet figures. A backend test seeds it, checks every API surface against the expected figures before and after a refresh, and writes the observed API payloads to a committed golden file. A frontend test renders the screens from that golden file and asserts the same figures.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - A score never claims a pass it did not observe (Priority: P1)

An operator reads a repo's checks and trusts that every "pass" came from a provider read. A check that no detector evaluated shows `unknown` with a reason that says so, not a pass.

**Why this priority**: This is #204 and a constitutional gate (Honest State). Every other explanation is built on statuses that must first be true.

**Independent Test**: Add a catalog check with no adapter detection, or interrogate through an adapter that does not report a check, and confirm that the repo detail, scorecard and catalog show it as `unknown` / `not_evaluated` and that it does not raise the score.

**Acceptance Scenarios**:

1. **Given** a catalog check that no adapter evaluates, **When** a repo is scored, **Then** the check is `unknown` with reason `not_evaluated` and does not count toward the numerator.
2. **Given** a GitHub connection without the file-read capability, **When** a repo is interrogated, **Then** file-based checks are `unknown` with reason `missing_permission` and their evidence says the scope is insufficient.
3. **Given** a Gitea connection, **When** a repo is interrogated, **Then** checks Gitea has no feature for are `unknown` with reason `unavailable` and evidence naming a platform gap, not a scope problem.
4. **Given** a snapshot stored before this change, **When** it is read, **Then** checks that are not a recorded fail or unknown show `unknown` / `not_evaluated` ("awaiting re-evaluation") until the next sync.

---

### User Story 2 - Every figure explains its numerator, denominator and coverage (Priority: P1)

From the Overview compliance tile, through the Scorecard row, to the Repo Detail header, the operator sees which checks were counted as passing, which were counted, which were excluded and how much of the policy Hangar actually observed. Repos and fleets with nothing measured say so instead of showing 100 or 0.

**Why this priority**: The prompt's core. An unexplained percentage cannot be acted on, and today two edge cases (all-suppressed → 100, empty fleet → 0) imply measurements that never happened.

**Independent Test**: Seed the shared fixture and check that each screen and API surface reports the same numerator, denominator, coverage and measured state as the hand calculation.

**Acceptance Scenarios**:

1. **Given** a repo with 30 scored checks (2 suppressed out of 32 enabled), 20 verified passes, 1 remediated, 4 fails, 1 pending and 4 unknowns, **When** the operator opens Repo Detail, **Then** it shows 21 counted ÷ 30 scored = 70%, coverage 26/30 = 87%, 2 suppressed, and lists each category.
2. **Given** a repo that suppresses every enabled check, **When** it is scored, **Then** its score is "not measured" (reason: all checks suppressed), not 100, and it is excluded from the fleet mean.
3. **Given** a fleet with no repos, **When** the overview is read, **Then** compliance is "not measured" (reason: no repos), not 0%.
4. **Given** the Overview compliance tile, **When** the operator follows it to the Scorecard and then to a repo, **Then** the fleet figure is the mean of the per-repo figures shown, and each repo figure matches its Repo Detail breakdown.

---

### User Story 3 - Every check is inventoried and traceable to catalog evidence (Priority: P2)

An operator or reviewer can look up any check by ID and see, for each provider, what Hangar observes, which grant it needs, what happens without that grant, and which action is available. From a Repo Detail finding, they can jump to that check's catalog entry.

**Why this priority**: It makes every determination auditable and closes the README catalog-count contradiction. It depends on US1's reasons.

**Independent Test**: Render the inventory from the registry and compare it with the committed docs; add a catalog check with no observations and confirm the drift test fails.

**Acceptance Scenarios**:

1. **Given** the catalog and the adapters, **When** the inventory is generated, **Then** `docs/checks.md` lists every catalog check by ID with label, group, native tier, tier fallback, and for each provider its observation, required capability and fallback.
2. **Given** a new catalog check without adapter observations, **When** the test suite runs, **Then** a test fails and names the missing observation.
3. **Given** the README, **When** the catalog size changes, **Then** a test fails until every "N checks" mention, each table row and each doc link match the registry.
4. **Given** a Repo Detail finding, **When** the operator follows its catalog link, **Then** the Catalog page opens at that check's entry, showing its ID and per-provider observations.

---

### User Story 4 - Dependency facts are separate and the graph blind spot is explicit (Priority: P2)

The operator can tell apart "a dependency-review workflow exists", "the dependency graph is enabled", "Dependabot alerts are on" and "security updates are on", and is told plainly that Hangar does not verify the dependency graph.

**Why this priority**: #110 showed a repo passing `dep_review` and `dependabot_alerts` while dependency review failed at runtime.

**Independent Test**: Read the `dep_review` finding, its catalog entry and `docs/checks.md`, and confirm that the label, the pass evidence and the inventory each state that the workflow's presence is the only thing observed.

**Acceptance Scenarios**:

1. **Given** a repo that has a dependency-review workflow, **When** its finding passes, **Then** the label reads "Dependency review workflow present" and the evidence states that dependency-graph enablement is not verified.
2. **Given** the inventory, **When** the dependency rows are read, **Then** workflow presence, alerts and security updates are separate checks with separate observations, and the dependency graph is listed as an explicit blind spot referencing #110.

---

### User Story 5 - `.hangar.json` suppressions are documented and re-evaluated after removal (Priority: P3)

A maintainer knows exactly which `.hangar.json` shapes are accepted, how reasons are shown, and that removing the file restores scoring on the next sync.

**Why this priority**: It closes the README-HANGAR-JSON gap. The behavior mostly exists; what is missing is proof through the poller and the documentation.

**Independent Test**: Sync a repo whose `.hangar.json` suppresses a check, then sync again after the file is removed, and confirm that the check is scored again.

**Acceptance Scenarios**:

1. **Given** a `.hangar.json` with an object entry carrying a reason, a bare-string entry, an unknown ID and a malformed entry, **When** it is parsed, **Then** the two valid entries suppress with the reason shown (an empty reason falls back to "Suppressed by .hangar.json"), and the unknown ID and the malformed entry are ignored.
2. **Given** a suppressed check, **When** a sync finds the file removed, **Then** the next snapshot has no suppression and the check is scored again.
3. **Given** malformed JSON, **When** the repo is interrogated, **Then** there are no suppressions and the rest of the snapshot is unaffected.

### Edge Cases

- A check is in both `fails` and `unknowns`: fail wins (adapters already de-duplicate; the domain keeps that precedence).
- A suppressed check that is also failing: suppression wins and it is excluded from both numerator and denominator.
- An enabled-check set of zero (every check disabled in policy): not measured, reason `no_enabled_checks`.
- A pending fix on a check that is now suppressed: suppression wins (unchanged).
- The policy disables a check: it leaves every repo's denominator. Coverage is computed over enabled, non-suppressed checks only.
- A stale snapshot: the score is still computed from the snapshot and flagged stale. Staleness never turns the score into "not measured".
- A provider 304 with a prior snapshot: the metadata checks carry forward both their determinations and their evaluated membership.

## Requirements *(mandatory)*

### Functional Requirements

**Honest determinations (#204)**

- **FR-001**: A provider snapshot MUST record the check IDs its detector evaluated in that interrogation (`evaluated`) and a reason for every unknown (`unknown_reasons`). Both MUST be persisted with the snapshot.
- **FR-002**: The effective status of a check MUST be `pass` only when the check is in `evaluated` and not in `fails` or `unknowns`, or when a remediation overlay applies (see FR-006). A check in none of the three MUST be `unknown` with reason `not_evaluated`.
- **FR-003**: Unknown reasons MUST be one of `missing_permission`, `unavailable`, `undeterminable`, `not_evaluated`. The GitHub, Gitea and demo adapters MUST assign them faithfully: capability absent or 403 → `missing_permission`; the platform has no equivalent → `unavailable`; the read succeeded but was indecisive → `undeterminable`; not wired → `not_evaluated`.
- **FR-004**: Evidence text MUST follow the reason. "Insufficient scope on this connection" MUST appear only for `missing_permission`.
- **FR-005**: Snapshots persisted before this change (no evaluated set) MUST yield `not_evaluated` for every check that is not a recorded fail or unknown, with evidence stating that re-evaluation is pending on the next sync.

**Determinations and score model**

- **FR-006**: Each finding MUST carry a structured **determination**, distinct from its display status: `verified_pass`, `remediated` (an overlay recorded the fix; no provider read has confirmed it), `pending` (fix PR open), `working`, `fail`, `unknown`, `suppressed`. Each finding MUST also carry its `unknown_reason` when unknown. The snapshot's `stale` flag is carried on the repo's score breakdown and shown beside each finding.
- **FR-007**: The repo score MUST be computed as: numerator = verified passes + remediated; denominator = enabled checks minus suppressed; coverage = (denominator − unknown) ÷ denominator. Unknowns stay in the denominator.
- **FR-008**: A repo MUST be "not measured" (score `null`) when it has zero enabled checks, every enabled check is suppressed, or no scored check holds a determination. The reason MUST be structured: `no_enabled_checks`, `all_suppressed` or `nothing_determined`.
- **FR-009**: Fleet compliance MUST be the rounded mean of measured repos' scores, `null` when no repo is measured, with a structured reason (`no_repos` or `no_measured_repos`). The "clear" count MUST count only measured repos at or above 85%.
- **FR-010**: Overview, Scorecard and Repo Detail MUST expose the same structured score breakdown per repo (numerator, denominator, enabled, suppressed, verified pass, remediated, pending, working, fail, unknown, coverage, measured, unmeasured reason, stale). The fleet summary MUST expose measured and unmeasured repo counts. The figures MUST agree across all three surfaces.
- **FR-011**: The UI MUST render "not measured" (with its reason) wherever a score is `null`, and MUST render the numerator ÷ denominator and coverage next to each repo score in Repo Detail and as a tooltip in the Scorecard and Overview rows.
- **FR-012**: The Repo Detail finding MUST show its determination (e.g. "Verified pass", "Fixed, awaiting re-read", "Missing permission", "Unavailable on this provider") and a stale marker when the snapshot is stale, and MUST link to the check's catalog entry.

**Inventory and docs**

- **FR-013**: Each live provider adapter (GitHub and Gitea; the demo provider makes no reads and serves seeded fixtures) MUST declare, as data in its module, one observation per catalog check: the observation text, the required capability (or none) and the fallback when it cannot be determined. A missing entry MUST fail a test.
- **FR-014**: `docs/checks.md` MUST be generated from the catalog and the adapter observations by a repository script with `render --write` and `check` modes. A test MUST fail when the committed file is out of date.
- **FR-015**: The catalog API MUST expose each check's per-provider observations, and the Catalog page MUST show the check ID and observations, anchored by ID.
- **FR-016**: The README check count (lines 54, 77, 191) and the `app_flow.py` docstring MUST state the registry size. A test MUST tie them to `len(CATALOG)` and require one README table row per catalog label (in addition to the existing doc_url mirror test). The misnamed test `test_catalog_has_exactly_31_checks` MUST be renamed to match what it asserts.
- **FR-017**: `docs/scoring.md` MUST document the score model, the determinations and reasons, staleness, the not-measured cases, the trace from Overview to catalog evidence, and `.hangar.json` validation, reasons and re-evaluation after removal.

**Dependency facts (#110)**

- **FR-018**: `dep_review` MUST be labelled "Dependency review workflow present", and its pass evidence MUST state that dependency-graph enablement is not verified. A check MAY carry pass evidence as data (`evidence_pass`).
- **FR-019**: The inventory and `docs/scoring.md` MUST list the dependency graph as an explicit blind spot referencing #110, separate from workflow presence, alerts and security updates.

**`.hangar.json`**

- **FR-020**: A test MUST prove, through the sync poller with a mocked provider, that a suppression applies on the sync after the file is committed and is lifted on the sync after it is removed.

**Shared fixture**

- **FR-021**: A committed, hand-calculated fixture MUST cover at least: two GitHub connections and one Gitea connection; unknowns of each reason; a `.hangar.json` override; an open fix PR (pending); a remediated fix; an all-suppressed repo; and a not-evaluated check. Its expected figures MUST be calculated by hand in the fixture, not by the code under test.
- **FR-022**: A backend test MUST seed the fixture and assert that Overview, Scorecard, Repo Detail and Catalog match the expected figures and agree with each other, both before and after a sync refresh. It MUST also assert that the API payloads equal a committed golden file.
- **FR-023**: A frontend test MUST render Overview, Scorecard and Repo Detail from that golden file and assert that the displayed figures equal the fixture's expected figures.

### Key Entities

- **Snapshot (Repo)**: gains `evaluated` (check IDs the detector evaluated; `null` for legacy rows) and `unknown_reasons` (check ID → reason).
- **Determination**: the per-finding explanation (`verified_pass`, `remediated`, `pending`, `working`, `fail`, `unknown`, `suppressed`) plus the optional `unknown_reason`.
- **Score breakdown**: per repo, the structured numerator, denominator, coverage and measured state. The fleet aggregate adds the measured and unmeasured counts.
- **Check observation**: per provider × check, the observation, required capability and fallback, declared by the adapter.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 0 checks show `pass` without a recorded evaluation, proven by a test that adds a data-only check.
- **SC-002**: For the shared fixture, 100% of per-repo and fleet figures agree across Overview, Scorecard, Repo Detail, the catalog pass counts and the UI, and equal the hand calculation before and after refresh.
- **SC-003**: 0 surfaces show 100 for an all-suppressed repo or 0 for an empty fleet.
- **SC-004**: 100% of catalog checks appear in the generated inventory for every provider. Adding a check without observations fails the suite.
- **SC-005**: The README count and links are checked by a test against the registry, and the count is correct (32).
- **SC-006**: Every `unknown` finding shown carries one of the four reasons, and the evidence text matches it.

## Assumptions

- The remediation overlay semantics (`fixed` → counted) are not changed here; spec 06 owns "Mark merged" and may move `remediated` out of the numerator without a model change.
- Staleness uses the existing `stale_after_seconds` setting (default 900 s); no new setting.
- No real-provider or packaged evidence can be gathered in this environment. Ledger claims needing it stay `unverified` with an explicit follow-up.
- The demo provider's seeded snapshots (seed.py) declare the seed-time catalog as evaluated; demo data remains opt-in and off by default.
- An Alembic migration adds the two nullable JSON columns to `repos`. Legacy rows read as "nothing evaluated".
