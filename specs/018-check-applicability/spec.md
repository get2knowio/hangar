# Feature Specification: Check applicability — score a repository only on the checks that fit it

**Feature Branch**: `018-check-applicability`

**Created**: 2026-12-22

**Status**: Draft

**Input**: User description: "Check applicability. Some catalog checks only make sense for some
kinds of repository: an MSRV badge or Rust toolchain rule only for Rust crates; a Python package
preflight / PyPI publish guard only for repositories that publish a Python package; a
release-signing check only for repos that publish releases. Each check declares, as data in the
catalog, which repositories it applies to, and Hangar determines applicability from the repository
itself (files and provider data it already reads, e.g. Cargo.toml, pyproject.toml with a
build-system and a publish workflow) — never from operator guesswork. A check that does not apply
to a repo is excluded from that repo's score (neither numerator nor denominator) and shown as 'not
applicable' with the evidence for that decision; it is never counted as a pass (Constitution VIII).
When applicability cannot be determined (unreadable evidence), the check is treated as applicable
and the finding is unknown — never silently dropped. Operators can see and override applicability
per repo with a stated reason (like a .hangar.json waiver), and every applicability decision is
explainable in the score breakdown. Applicability is distinct from catalog versions/preview
(#263/#264: those are about time; this is about kind of repo) and from waivers (operator opt-out
with reason). Request cost: reuse reads the sync already does (#226 conditional cache); state any
new reads and their cost. Scope for the first version: the mechanism plus applicability rules for
the existing checks that obviously need it (audit the 34-check catalog in
backend/src/hangar/domain/checks/ and docs/checks.md and list which ones, with rationale) — not the
new Python preflight checks themselves."

## Why this exists (grounded in the code at `15030fa`)

Today every scored check is applied to every repository, and four detectors resolve "the thing
this check is about does not exist here" as a **pass by vacuity** — a figure that says something
was verified when nothing was:

| Check | What its detector does on a repo the check is not about | Where |
|---|---|---|
| `pinned_deps` (Docker base images pinned) | No `Dockerfile` → **pass** ("no Dockerfile → pass" in the observation table) | `providers/github/detection.py` `_files_group`; `OBSERVATIONS["pinned_deps"]` |
| `actions_pinned_sha` | No workflow files → no unpinned `uses:` → **pass** | `_workflows_group` (`_has_unpinned_action([])` is false) |
| `dangerous_workflow` | No workflow files → **pass** | `_workflows_group` (`workflow_is_dangerous([])` is false) |
| `release_health` | No release → **pass** ("pass when there is no release") | `_release_group`, `_release_pending_days` |

Three more are permanent drags on repositories they cannot apply to:

| Check | Outcome on a repo it does not fit | Effect |
|---|---|---|
| `signed_releases` | A repository that has never published a release **fails** "Releases signed" | lowers the score for a release it does not make |
| `lockfile` | A docs- or config-only repository with no package manifest **fails** "Lockfile present" | lowers the score for dependencies it does not have |
| `two_fa` | A user-owned repository (the owner is not an organization) is `unknown / unavailable` forever | sits in the denominator with no possible remedy |

The existing per-repo opt-out (`.hangar.json` `ignore`, shown as `suppressed`) is a statement by the
repository's maintainer and has to be committed to every repository; preview (#263) is about *when*
a check entered the catalog. Neither answers "is this check about this kind of repository?" from
the repository itself.

## Clarifications

### Session 2026-12-22 (unattended; recommended answers auto-accepted)

- Q: When several things say a check should not count for a repo — a `.hangar.json` suppression, an
  operator applicability override, the derived applicability, an in-flight remediation — which one
  decides what the finding shows?
  → A: **Suppression first, then an operator applicability override, then derived applicability,
  then the remediation overlay and the detector's result.** A committed `.hangar.json` opt-out keeps
  today's behaviour exactly (it is the repository maintainer's explicit statement); an operator
  override beats what Hangar derived (that is what an override is for); a check that does not apply
  offers no remediation, so the overlay comes after it. All three exclusions keep the check out of
  the numerator and the denominator, and each is reported under its own name.
- Q: When applicability cannot be determined, what does the finding say and why?
  → A: **`unknown`, with the new reason `applicability_undetermined`** — unless the detector itself
  already reported the check `unknown`, in which case the detector's reason stands (e.g. Gitea's
  `two_fa` stays `unavailable`). The detector's own pass or fail is not shown as the determination
  (it may be a vacuous pass or a fail for something the repo does not have); the evidence names the
  repository fact that could not be read and why. The check stays in the denominator.
- Q: Where do operator overrides live, and are they a per-repo-only action?
  → A: **In Hangar's own store, per (connection, repository, check), set through the UI or API**,
  each with a required reason, the actor and the time, and each change recorded as a score-history
  entry. One request may name **many repositories** (the same decision and reason for each), so an
  override can be applied from the catalog across a selection of repos as well as from one repo's
  page — not limited to a per-repo activity (owner's stated preference for #263 acceptance, applied
  here). Overrides may say *applies* or *does not apply*. Adding an applicability block to the
  in-repo `.hangar.json` is deferred.
- Q: The first applicability rules change scores on upgrade (vacuous passes leave the numerator and
  denominator; some fails leave the denominator). Do they take effect on upgrade, or wait in a
  preview-like state for an operator to accept them?
  → A: **They take effect on upgrade, announced, not gated.** A vacuous pass is a fabricated pass
  (Constitution VIII); gating the correction behind acceptance would keep a figure Hangar knows to
  be false. The upgrade records one install-scope score-history entry naming the rules introduced,
  so the change in every repo's figure reads as a rule change, not as repositories getting worse,
  and the catalog shows how many repositories each rule excludes. (The owner has said a score change
  from new rules is acceptable for their install.)
- Q: How do not-applicable checks appear on the Scorecard matrix, on preview checks and in counts?
  → A: **Shown, never hidden, never counted as a pass or a fail.** A matrix cell reads *not
  applicable* with its own glyph; per-check failure counts and the top-drift roll-up exclude it; the
  catalog shows a per-check *not applicable* count. Applicability applies to preview checks too: a
  preview check that does not apply to a repo is counted as `preview_not_applicable`, not in
  `preview` or `preview_fail`.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - A score counts only the checks that fit the repository (Priority: P1)

An operator looks at a documentation repository with no Dockerfile, no workflows, no package
manifest and no releases. Today it is credited with passes for Docker base images, action pinning,
dangerous workflows and release health it never had, and failed for a lockfile and release signing
it has no reason to have. After this feature those checks read *Not applicable* on Repo Detail,
each with the evidence ("No Dockerfile at the repository root at commit abc1234"), and the
repository's score is computed from the checks that remain.

**Why this priority**: It is the honesty fix — it removes fabricated passes (Constitution VIII) and
unfixable fails from every figure Hangar shows.

**Independent Test**: Sync a mocked repository with no Dockerfile, workflows, manifest or release;
confirm the rule-bearing checks are `not_applicable` with evidence, appear in neither numerator nor
denominator, and that Overview, Scorecard and Repo Detail report the same hand-calculated figure.

**Acceptance Scenarios**:

1. **Given** a repository with no `Dockerfile` at its root, **When** it is synced, **Then**
   `pinned_deps` is *not applicable*, its evidence names the missing Dockerfile and the revision
   read, and it counts toward neither the numerator nor the denominator.
2. **Given** the same repository later gains a `Dockerfile` with an unpinned `FROM`, **When** the
   next sync runs, **Then** `pinned_deps` applies again and is a `fail`.
3. **Given** a repository whose owner is a user account, **When** it is synced on GitHub, **Then**
   `two_fa` is *not applicable* (evidence: the owner is a user, not an organization) instead of a
   permanent `unknown`.
4. **Given** a repository that has published releases, **When** it is synced, **Then**
   `signed_releases` and `release_health` apply and are evaluated as they are today.
5. **Given** any repository, **When** a check is not applicable, **Then** it is never shown or
   counted as a pass anywhere (finding, glyph, breakdown, catalog pass count, agent findings).

---

### User Story 2 - Unreadable evidence never drops a check (Priority: P1)

An operator's connection lacks the file-read grant, or a repository's tree is truncated. Hangar
cannot tell whether the repository has a Dockerfile, so it cannot tell whether `pinned_deps` applies.
The check stays in the score as `unknown`, with the reason *applicability undetermined* and evidence
saying what could not be read — never silently excluded, never a pass.

**Why this priority**: Without it, losing access could *raise* a score by excluding checks — the
exact failure Constitution VIII and docs/scoring.md ("lost access can never raise a score") forbid.

**Independent Test**: Sync a repository with the file-read grant withheld (and, separately, with a
truncated tree that does not list `Dockerfile` and a forbidden direct read); confirm every
rule-bearing check whose evidence was unreadable is `unknown` / `applicability_undetermined` (or the
detector's own unknown reason) and remains in the denominator.

**Acceptance Scenarios**:

1. **Given** a connection without the file-read grant, **When** a repository is synced, **Then**
   `pinned_deps`, `actions_pinned_sha`, `dangerous_workflow` and `lockfile` are `unknown` and in the
   denominator; their evidence says why they could not be determined.
2. **Given** the latest-release read is forbidden, **When** the repository is synced, **Then**
   `signed_releases` and `release_health` are `unknown` — the detector records the refused read
   (`missing_permission`), which stands per FR-009 — not excluded and not passed, with or without
   an operator override saying they apply.
3. **Given** a snapshot stored before this feature (no repository facts recorded), **When** it is
   read after the upgrade and before the next sync, **Then** the repository reads *not measured /
   awaiting evaluation* rather than a figure computed without applicability.

---

### User Story 3 - Every applicability decision is explainable (Priority: P2)

An operator wants to know why `lockfile` does not count for a repository. Repo Detail shows the
check as *Not applicable*, the rule ("applies to repositories with a package manifest Hangar knows a
lockfile for"), the repository fact behind it with its evidence, and whether the decision was
derived or overridden. The score breakdown names how many and which checks were excluded as not
applicable, and the catalog states, for each check, which repositories it applies to.

**Why this priority**: Explainable scores are spec 004's promise; an exclusion that cannot be traced
is indistinguishable from a bug.

**Independent Test**: For one repository, read the Repo Detail and catalog responses and reconstruct
the score by hand from `score` (including `not_applicable` and the ids it names) and each check's
`applicability` block.

**Acceptance Scenarios**:

1. **Given** a repository with excluded checks, **When** the operator opens Repo Detail, **Then** the
   breakdown reads e.g. `22 ÷ 26 scored · 4 not applicable`, and each excluded check shows its rule,
   the fact, the fact's evidence and the source (derived / operator).
2. **Given** the catalog page, **When** the operator views a rule-bearing check, **Then** it shows
   *Applies to* in words and the count of repositories it does not apply to.
3. **Given** Repo Detail, **When** the operator expands *Repository facts*, **Then** every fact
   Hangar recorded for the repository is listed with its value (yes / no / could not be determined)
   and evidence.

---

### User Story 4 - The operator overrides applicability with a reason (Priority: P2)

A repository has a `Dockerfile` used only as a test fixture; the operator marks `pinned_deps` as
*does not apply* for it, with the reason "Test fixture image, never built or shipped". Another
repository has not published a release yet but will; the operator marks `signed_releases` as
*applies* so it is scored now. Both are visible, attributed, reversible, and recorded in score
history.

**Why this priority**: Derived rules will be wrong for some repositories; the escape hatch must be
explicit and auditable rather than a reason to drop the rule.

**Independent Test**: Through the API, preview then apply an override on two repositories at once,
confirm the impact preview matched the resulting scores, confirm a missing reason is refused, clear
one override and confirm the derived decision returns.

**Acceptance Scenarios**:

1. **Given** a repository where `pinned_deps` applies, **When** the operator sets *does not apply*
   with a reason, **Then** the check reads *Not applicable · operator* with that reason, the actor
   and the time, and the score is recomputed.
2. **Given** an override request without a reason (or a blank one), **When** it is submitted,
   **Then** it is refused and nothing changes.
3. **Given** a selection of repositories from the catalog, **When** the operator applies one override
   to all of them, **Then** each changes and one score-history entry per repository records it.
4. **Given** an existing override, **When** the operator clears it, **Then** the derived decision
   applies again and the change is recorded.
5. **Given** two connections each with a repository named `acme/api`, **When** an override is set on
   one, **Then** the other is unaffected.
6. **Given** any override change, **When** the operator confirms it, **Then** a dry-run impact
   (each repository's score before/after and the fleet figure before/after) was shown first.

---

### User Story 5 - Applicability flows through remediation and agents (Priority: P3)

A check that does not apply to a repository offers no fix: bulk remediation plans exclude it with
the reason *not applicable*, the remediate endpoint refuses it, and the agent findings API reports
it as `not_applicable` with its evidence rather than as a failure to fix.

**Why this priority**: Consistency — a not-applicable finding must not invite a pull request.

**Independent Test**: Plan a bulk remediation for `lockfile` across a fleet including a
manifest-less repository; confirm it is excluded with `not_applicable`. Call the agent findings
endpoint for that repository; confirm `status: not_applicable`.

**Acceptance Scenarios**:

1. **Given** a bulk plan for a check, **When** a target repository is not applicable, **Then** it is
   excluded with reason `not_applicable`.
2. **Given** a not-applicable check, **When** a remediation or an agent fix plan is requested for it,
   **Then** it is refused with a structured reason; nothing is written and no audit entry claims an
   action.

### Edge Cases

- **Applicability changes between syncs** (a Dockerfile is added or removed): the next sync re-derives
  it; nothing is carried over except an operator override.
- **304 on the repository body**: facts derived from the repository body (owner kind) are carried
  forward from the previous snapshot's recorded facts, exactly as the metadata checks are today.
- **Truncated tree**: a path found is present; a path not found is *not known* (the tree index
  already answers `None`); the dependent fact is undetermined unless a read already made settles it.
- **Empty repository**: no files, no release — every file-based fact is *no* (the empty tree is
  authoritative, as today), so the file-based rules exclude their checks.
- **Override on a check with no rule**: *does not apply* is allowed (an operator decision, recorded
  and shown as such); *applies* would change nothing and is refused.
- **Override *applies* where the fact says no or is undetermined** (e.g. `pinned_deps` forced on
  a repo without a Dockerfile, or whose Dockerfile read was refused): a recorded fail or detector
  unknown is used and the evidence says it rests on an override, but a **pass is never shown** —
  there was nothing (or nothing readable) to inspect. The finding is `unknown` with the reason
  `override_without_subject` (fact *no*) or `applicability_undetermined` (fact undetermined;
  the detector's own unknown reason stands when it recorded one). *(Amended after code review:
  the original wording let a vacuous detector pass through and raised a score — Constitution
  VIII.)*
- **Override for a repository that is later renamed or removed**: it follows a rename (same as
  per-repo acceptance) and is removed with the repository.
- **Suppressed and not applicable at once**: the finding reads *suppressed* (precedence), and the
  breakdown counts it once, as suppressed.
- **Every scored check excluded** (all suppressed or not applicable): the repository is *not
  measured*, never 100%.
- **Remediation in flight for a check that stops applying**: the finding reads *not applicable*; the
  remediation record stays visible and reconcilable on Repo Detail.
- **Remediation in flight for a check whose applicability is undetermined**: the finding reads
  `unknown` (the overlay is not used); the remediation record stays visible on Repo Detail.
- **Demo connection**: the offline simulator reports facts too, so demo repositories exercise the
  feature.
- **Gitea**: facts it can read are derived the same way; a fact it cannot read (owner kind) is
  undetermined, and the detector's `unavailable` reason for `two_fa` stands.

## Requirements *(mandatory)*

### Functional Requirements

**Catalog data**

- **FR-001**: A catalog check MUST be able to declare, as data, the repository facts it applies to
  (applies when *any* named fact is true). A check with no declaration applies to every repository.
  Adding or changing a rule MUST be a catalog data edit, never dashboard code (Constitution IV).
- **FR-002**: The repository facts MUST be a single, provider-neutral vocabulary defined once, each
  with a label and a plain-language description. The first version defines: *has a Dockerfile*, *has
  CI workflows*, *publishes releases*, *has a package manifest Hangar knows a lockfile for*, *owned
  by an organization*.
- **FR-003**: The first version MUST ship applicability rules for exactly these checks:
  `pinned_deps` (has a Dockerfile), `actions_pinned_sha` and `dangerous_workflow` (has CI
  workflows), `release_health` and `signed_releases` (publishes releases), `lockfile` (has a
  package manifest Hangar knows a lockfile for), `two_fa` (owned by an organization). Every other
  check MUST remain universal; the audit and its rationale are recorded in research.md.

**Deriving facts**

- **FR-004**: Each provider adapter MUST derive every fact from reads the sync already makes, and
  record for each fact a value of *yes*, *no* or *undetermined*, the evidence, and (when
  undetermined) the reason. No operator input may set a fact.
- **FR-005**: Deriving facts MUST add **no provider request** to a repository's sync in any shape
  covered by the request-measurement tests (typical, head-less), on GitHub or Gitea; the locked
  per-endpoint counts MUST stay unchanged.
- **FR-006**: A fact MUST be *undetermined* — never *no* — when the read it rests on was refused,
  failed, truncated without settling it, or not made for lack of a grant.
- **FR-007**: Facts MUST be stored with the snapshot, connection-scoped, replaced on every full
  observation, and carried forward on a 304 for facts that rest on the unchanged resource.

**Determination & score**

- **FR-008**: A check whose rule evaluates to *does not apply* for a repository MUST have the
  determination `not_applicable` and the display status `not_applicable`, and MUST be in neither the
  numerator nor the denominator of that repository's score.
- **FR-009**: A check whose rule cannot be evaluated (no named fact is *yes* and at least one is
  *undetermined*) MUST be treated as applicable and MUST be `unknown`, with reason
  `applicability_undetermined` unless the detector itself reported it unknown (its reason then
  stands). It MUST stay in the denominator.
- **FR-010**: Precedence MUST be: `.hangar.json` suppression → operator applicability override →
  derived applicability → remediation overlay → detector result.
- **FR-011**: A `not_applicable` check MUST never be counted or displayed as a pass on any surface
  (Overview, Scorecard, Repo Detail, catalog counts, agent findings, verification).
- **FR-012**: The score breakdown MUST report the number of scored checks excluded as not applicable
  and their ids, the checks whose applicability was decided by an operator override, and, separately,
  preview checks that do not apply (`preview_not_applicable`). `denominator = enabled − suppressed −
  not_applicable`.
- **FR-013**: A repository whose scored checks are all suppressed or not applicable MUST be *not
  measured* with a reason, never 100%.
- **FR-014**: A snapshot stored before facts were recorded MUST read *awaiting evaluation* until its
  next sync, never a figure computed without applicability.
- **FR-015**: Overview, Scorecard and Repo Detail MUST compute the figure through the same breakdown
  function, so the three agree by construction.

**Explainability & UI**

- **FR-016**: Repo Detail MUST show, per check, its applicability (applies / not applicable /
  undetermined), the rule in words, the facts it rests on with their evidence, and the source
  (derived or operator, with reason, actor and time); and MUST list the repository's facts.
- **FR-017**: The Scorecard MUST show not-applicable cells with a distinct glyph and label, exclude
  them from failure counts and the top-drift roll-up, and the score tooltip MUST name the
  not-applicable count.
- **FR-018**: The catalog MUST show each check's rule in words (or "every repository") and how many
  repositories it does not apply to, and MUST expose the rule as structured data.
- **FR-019**: Every shared value (fact labels, the new status and unknown reason) MUST be
  single-sourced and reach the frontend through the generated contract types (Constitution VII).

**Overrides**

- **FR-020**: An operator MUST be able to set, per (connection, repository, check), *applies* or *does
  not apply*, with a required non-blank reason; the actor and time MUST be recorded.
- **FR-021**: One request MUST be able to apply the same override to many repositories; every change
  MUST be previewable as a dry run showing each repository's score before and after and the fleet
  figure before and after, and the preview MUST match the result.
- **FR-022**: Clearing an override MUST restore the derived decision on the next read (no sync
  needed).
- **FR-023**: Every override set or cleared MUST append one score-history entry per repository with
  an annotation (e.g. `−1 check (pinned_deps: not applicable, operator)`).
- **FR-024**: Overrides MUST be connection-scoped, MUST follow a repository rename, MUST be removed
  with the repository, and MUST never be written by sync.
- **FR-025**: An override referring to a non-catalog check, or an *applies* override on a check with
  no rule, MUST be refused with a structured error and change nothing.

**Upgrade**

- **FR-026**: The upgrade that introduces the rules MUST record one install-scope score-history entry
  naming the rules introduced (only on an install that already holds a policy), and MUST create no
  override.

**Remediation & agents**

- **FR-027**: Bulk remediation plans MUST exclude a not-applicable target with the exclusion reason
  `not_applicable`; the remediate endpoint and the agent fix plan MUST refuse a not-applicable check
  with a structured reason; nothing is written and no audit entry claims an action.
- **FR-028**: Agent findings, verification and reconcile results MUST report `not_applicable` as its
  own value with its evidence.

**Docs & claims**

- **FR-029**: docs/scoring.md MUST document applicability (facts, rules, precedence, undetermined,
  overrides, upgrade); docs/checks.md (generated) MUST show each check's *Applies to*; docs/sync-cost.md
  MUST state that facts add no request; the operator guide MUST cover overrides; the release ledger
  MUST carry a claim for this feature, recorded honestly as unverified with mocked tests only.

### Key Entities

- **Repository fact**: a provider-neutral statement about one repository at one observation —
  identifier, value (yes / no / undetermined), evidence, reason when undetermined.
- **Applicability rule**: part of a catalog check — the facts that make the check apply (any-of), and
  a plain-language description.
- **Applicability decision**: per (repository, check) — applies / not applicable / undetermined, its
  source (derived / operator) and the evidence; computed at read time, not stored.
- **Applicability override**: per (connection, repository, check) — decision, reason, actor, time.
- **Score-history entry** (existing, #263): extended with override and rule-introduction annotations.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: On the hermetic fixture fleet, zero checks are counted as a pass for a repository the
  check does not apply to (today: four vacuous passes on a repository with no Dockerfile, no
  workflows and no release).
- **SC-002**: For every repository in the fixture, the score reconstructed by hand from the Repo
  Detail response (breakdown plus per-check applicability) equals the figure on Overview, Scorecard
  and Repo Detail.
- **SC-003**: Withholding a grant never raises any repository's score in the fixture (asserted for
  the file-read grant and a forbidden release read).
- **SC-004**: A sync of the request-measurement fixtures issues exactly the same requests per endpoint
  as before the feature (0 new requests).
- **SC-005**: An operator can override applicability for several repositories in one action, with
  the impact previewed first, and every change appears in score history with actor and reason.
- **SC-006**: Every not-applicable finding on Repo Detail shows its evidence; none shows a generic
  placeholder.

## Assumptions

- Python package / PyPI publish detection (pyproject `[build-system]` plus a publish workflow) and
  the Rust-crate fact are **not** part of the first version: no first-version rule uses them, and
  reading `pyproject.toml` content would add a blob read. They arrive with the checks that need them
  (the fact vocabulary is designed to grow by one data entry plus adapter derivation).
- `lockfile` detection's own coverage (it does not recognise `go.sum`, `Gemfile.lock`,
  `composer.lock`, `Pipfile.lock`) is unchanged; the *package manifest* fact therefore names only the
  ecosystems whose lockfile Hangar recognises (npm-family `package.json`, Python `pyproject.toml`,
  Rust `Cargo.toml`). Extending both together is a follow-up.
- "Publishes releases" means the provider reports at least one published release; tags without a
  release and release automation configured but never run do not count (an operator *applies*
  override covers a repository about to start releasing).
- Overrides are operator actions on Hangar's own store; the repository maintainer's committed
  `.hangar.json` stays the in-repo mechanism (suppression).
- A single fleet-wide policy (as today); rules are catalog data, not policy, so they need no
  per-policy variation in this version.
- The owner has accepted that introducing rules changes some scores on upgrade.
