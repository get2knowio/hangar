# Feature Specification: Accurate operator docs and support boundaries

**Feature Branch**: `015-operator-docs`

**Created**: 2026-12-16

**Status**: Draft

**Input**: "Before We Announce" prompt 11, *Publish accurate operator docs and support
boundaries* (verbatim):

> Specify a README that lets a stranger decide fit, see the current product, install a pinned
> image and find help. Separate the operator guide from development setup. Cover the tested
> support matrix, permissions, data stored and sent, authentication, network diagram, webhook
> reachability, polling limits, scoring examples, remediation tiers, backup, upgrade, uninstall
> and troubleshooting. Reconcile Gitea wording, catalog count, image tags and config examples
> with the candidate. Identify the AGPLv3 license and source link. Publish version-specific
> changes and known limitations.
>
> Review #62 against current repository settings and record evidence or an explicit
> disposition per applicable control. Verify issue forms, redaction guidance, private reporting
> availability, supported version policy and ownership of the stated seven-day
> acknowledgment. Check links and commands as an unauthenticated reader. Require a second
> person to follow the guide from empty host to real results without private instructions,
> and demonstrate where to report a bug versus a sensitive issue.

Scope header (parent session, batch 6): this run changes **no product code**. It owns
`README.md`, a new operator guide under `docs/`, `SECURITY.md`, `CONTRIBUTING.md`, the issue
forms under `.github/ISSUE_TEMPLATE/`, the #62 control review and the link checker. Two
sibling runs own adjacent docs that do not exist on `main` yet: spec 013 owns
`docs/connecting.md` (provider connection and the permissions-by-signal table) and spec 014
owns `docs/quickstart.md` and everything under `deploy/`. This spec links to those paths and
does not duplicate them. The parts that need a real person — a second person following the
guide from an empty host, and the owner deciding who answers security reports within seven
days — are written as procedures, recorded as unverified in the release ledger and filed as
ONE owner-evidence issue. Nothing in this spec records them as done.

## Clarifications

### Session 2026-12-16 (unattended; recommended answers auto-accepted)

- Q: Which release do the docs describe — the newest published release (0.3.11) or `main`?
  → A: **`main`, the next release**, stated plainly. 0.3.11 predates the access-mode settings
  (spec 003) and everything else under `[Unreleased]` in the CHANGELOG, so a guide written for
  it would describe a product that `main` no longer is. The README names the newest published
  release, says what it lacks, and links its own README at the `v0.3.11` tag for anyone running
  it. Rationale: version-specific honesty without maintaining two guides.
- Q: How does the README tell an operator to "install a pinned image" when no image built from
  `main` has been released?
  → A: Pin by **version tag plus digest** from the release record (spec 005), and say that the
  first release carrying a release record is pending (#216). Until then the guide's install
  path is the pinned 0.3.11 image only for evaluation, with its limits named, or a build from
  source. Never tell a reader `latest` is the newest release: the ledger records it is not
  (claim `REL-TAGS`, failed).
- Q: Where does the operator guide live and how is it split from development setup?
  → A: `docs/operator-guide.md` is the single operator entry point; the configuration
  reference moves from `CONTRIBUTING.md` to `docs/configuration.md`; `CONTRIBUTING.md` keeps
  only development setup, tests and the spec workflow. Existing focused pages
  (`docs/operations/`, `docs/sync-cost.md`, `docs/scoring.md`, `docs/checks.md`,
  `docs/release/image-verification.md`, `docs/agent-*.md`, `docs/remediation-bulk.md`) stay
  where they are and are linked, not copied.
- Q: What does "Gitea" get called?
  → A: **Experimental**, everywhere. The ledger's adopted scope decision (`DEC-2026-12-15`)
  excludes Gitea from the beta as experimental until a real-provider run exists, so
  "first-class" and "designed-for" are both replaced by "experimental: implemented, tested
  only against simulated Gitea". The same rule applies to every row of the support matrix:
  the docs repeat the ledger's classification, never a stronger one.
- Q: Private vulnerability reporting is **disabled** on the repository (observed anonymously
  via the REST API on 2026-12-16), yet SECURITY.md and both issue-template links send
  reporters to it. What should SECURITY.md say?
  → A: State the observed fact and keep private reporting as the intended channel; enabling
  it is an owner action recorded in the owner-evidence issue. Until it is enabled, the
  fallback is a **content-free contact request** (a public issue from a dedicated form that
  asks for no details), after which the maintainer opens a private channel. The issue form
  repeats "no details here". Never invent an email address or a person.
- Q: Who owns the stated seven-day acknowledgment?
  → A: **Open owner decision.** The docs keep the seven days as a *target*, say that the
  responder has not been named, and the ledger records claim `SECURITY-ACK` as unverified
  with the owner-evidence issue as follow-up. No owner is invented.
- Q: What is the supported-version policy?
  → A: Pre-1.0 beta: security fixes ship only in a **new release** on the highest stable
  version line; there are no backports; images published before the spec 005 pipeline
  (0.3.11 and earlier) carry no signature or provenance. The policy names version tags, not
  the `latest` alias.
- Q: What does "check links and commands as an unauthenticated reader" become?
  → A: (a) A standard-library link checker, `scripts/check_links.py`, that verifies every
  relative link and `#anchor` in the published Markdown (README, CONTRIBUTING, SECURITY,
  CHANGELOG, `docs/**`, `deploy/**`, `.github/**`), runs in CI through the backend test suite
  with no network, and has an opt-in `--external` mode that checks absolute links
  **without credentials**. (b) The external run and the documented read-only commands are
  executed once by this run without any token and the results — including what could not be
  checked from this environment — are recorded in the control review. Links to the two
  sibling docs that do not exist yet are declared in a small pending list, each naming the
  spec that creates it; a pending path that exists is checked normally.
- Q: What is "the #62 control review"?
  → A: `docs/release/repository-controls.md`: one row per #62 control plus the repository
  settings this spec's acceptance names (private reporting, issue forms, discussions link,
  branch protection), each with the evidence observed through the REST API (anonymous where
  possible), or "not visible to this reviewer" and a disposition: *done*, *owner action*, or
  *decided not to adopt* with the reason. Settings that need admin rights to read are recorded
  as unverified, never guessed.
- Q: How is "see the current product" met without a running deployment?
  → A: Screenshots of the current SPA served by the backend with **demo data**, each captioned
  as demo data, taken from this branch. If they cannot be produced, the README describes the
  screens in text and a tracked issue holds the screenshots; prototype images are never
  presented as the product.
- Q: How is the second-person run proven?
  → A: It is not proven by this spec. The guide carries a "fresh-host walkthrough" procedure
  with the evidence a tester records; one owner-evidence issue asks for the run; the ledger
  claims `SC-006` and the new `DOCS-OPERATOR-GUIDE` stay unverified until it is recorded.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - A stranger decides fit and finds help from the README (Priority: P1)

A maintainer who has never heard of Hangar opens the repository. Within the README they learn
who Hangar is for and not for, what it does today and what it does not, which release is
current and what it lacks, how to install a pinned image, the license and where the source is,
where the operator guide lives, and where to report a bug versus a security problem.

**Why this priority**: The README is the first and often only page a stranger reads; every
other story depends on it pointing to the right place with accurate claims.

**Independent Test**: Read the README alone and answer: Is this for a team? (no — single
operator), Which providers are supported for the beta? (GitHub.com via App; the rest
experimental), What is the newest release? (0.3.11, predates `main`), What license? (AGPLv3,
linked), Where do I report a vulnerability? (SECURITY.md). Each answer must match the ledger.

**Acceptance Scenarios**:

1. **Given** the README, **When** a reader looks for the catalog size, **Then** every count
   equals the registry's (`len(CATALOG)`), enforced by the existing inventory test.
2. **Given** the README, **When** a reader looks for Gitea support, **Then** it is called
   experimental, consistent with the ledger's scope decision.
3. **Given** the README, **When** a reader looks for the cost of an unchanged poll, **Then** it
   does not claim zero quota; it states what is conditional and links the measured cost.
4. **Given** the README, **When** a reader looks for the license, **Then** it names the GNU
   Affero General Public License v3 and links `LICENSE` and the source repository.
5. **Given** the README, **When** a reader wants to install, **Then** they are told to pin a
   version tag and digest, told that `latest` is not a reliable pointer today, and linked to
   the quickstart and the operator guide.

---

### User Story 2 - An operator runs Hangar from the operator guide (Priority: P1)

An operator deploying Hangar for real reads one guide that covers the support matrix,
permissions, data stored and sent, authentication, a network diagram, webhook reachability,
polling limits, scoring examples, remediation tiers, backup, upgrade, uninstall and
troubleshooting, without reading development setup.

**Why this priority**: The constitution (Principle V) requires a second person to stand Hangar
up from the docs alone; operator facts mixed into a contributor guide fail that.

**Independent Test**: Every section named in the prompt exists in `docs/operator-guide.md`,
each either states the facts or links the single page that does; development commands
(`pip install -e`, `npm run dev`, `pytest`) appear only in CONTRIBUTING.md.

**Acceptance Scenarios**:

1. **Given** the operator guide, **When** an operator looks up a `HANGAR_*` variable, **Then**
   `docs/configuration.md` lists every setting the application reads (enforced by the existing
   settings-trace test, now pointed at that page).
2. **Given** the support matrix, **When** compared with the ledger's matrix, **Then** every
   path carries the ledger's classification and none is called supported.
3. **Given** the uninstall section, **When** followed, **Then** it names the container, the
   volumes, the stored credential copies at the provider (GitHub App, tokens, webhooks) and
   the IdP/proxy registrations to remove.

---

### User Story 3 - A reporter knows where a bug goes and where a sensitive issue goes (Priority: P2)

Someone who found a bug files it through a form that asks for the version, the access mode and
the provider, and warns them what not to paste. Someone who found a vulnerability is steered
away from public issues to the private channel that actually exists today.

**Why this priority**: Pointing reporters at a disabled channel loses reports or pushes them
into public issues.

**Independent Test**: Open the issue chooser config and the forms: every link resolves to a
channel that is enabled (discussions are disabled, so no discussions link); the bug form
carries redaction guidance; SECURITY.md states the observed state of private reporting.

**Acceptance Scenarios**:

1. **Given** the bug form, **When** a reporter fills it in, **Then** it asks for version or
   digest, access mode, provider and deployment, and tells them to redact tokens, keys,
   private repository names, hostnames and identities, and to prefer the secret-free
   `GET /api/v1/access` export.
2. **Given** private reporting is disabled, **When** a reporter reads SECURITY.md, **Then** it
   says so and gives a content-free fallback, without inventing a contact.

---

### User Story 4 - A maintainer audits repository controls (#62) (Priority: P2)

The maintainer reads one table of the repository's own hygiene controls with the evidence
observed and a disposition per control.

**Why this priority**: Hangar asks operators to hold their repositories to a policy; its own
repository should show the same evidence honestly.

**Independent Test**: Every control listed in #62 has a row with an observation date, the
API endpoint or reason it could not be observed, and a disposition.

**Acceptance Scenarios**:

1. **Given** a setting visible anonymously (secret scanning status, topics, private reporting,
   branch protection), **When** the review is read, **Then** it records the observed value.
2. **Given** a setting not visible to the reviewer (workflow-permission default, org 2FA,
   dependency graph), **Then** it is recorded as not visible and unverified, with an owner action.

---

### User Story 5 - Links and commands stay correct (Priority: P3)

A contributor who renames a doc or a heading learns in CI that a link broke.

**Independent Test**: Break one relative link and one anchor in a temporary tree; the checker
reports both and exits non-zero; on the committed tree it exits zero.

**Acceptance Scenarios**:

1. **Given** the committed Markdown, **When** the backend test suite runs, **Then** the link
   check passes with no network access.
2. **Given** a link to a pending sibling doc, **When** that doc does not exist, **Then** it is
   accepted only because it is declared pending with its owning spec; **When** it exists,
   **Then** it is checked like any other link.

### Edge Cases

- A heading containing punctuation, backticks or an em dash: anchors are computed the way
  GitHub renders them (lowercase, punctuation stripped, spaces to hyphens, duplicates
  suffixed `-1`, `-2`).
- Links inside fenced code blocks are not links and are ignored.
- A link to a directory resolves if the directory exists.
- Absolute GitHub links back into this repository's `blob/main` are external; they are
  checked only by `--external`.
- An external host that refuses unauthenticated readers (login wall) is reported as such,
  not as broken and not as passing.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The README MUST state who Hangar is for and not for, the current product
  status, the newest published release and what it lacks relative to the docs, how to install
  a pinned image, where the operator guide and quickstart are, the license (GNU AGPLv3, linked)
  with the source link, and where to report bugs versus security issues.
- **FR-002**: The README MUST keep the check-catalog tables and every count equal to the
  registry (existing tests), and MUST NOT claim that an unchanged poll costs no quota.
- **FR-003**: Gitea, GitHub PAT, GHES, GHEC data residency, Postgres, arm64 and bulk writes
  MUST be described with the classification the ledger's adopted decision gives them.
- **FR-004**: `docs/operator-guide.md` MUST cover: support matrix, permissions, data stored and
  sent, authentication, network diagram, webhook reachability, polling limits, scoring
  examples, remediation tiers, backup, upgrade, uninstall, troubleshooting, known limitations
  and getting help — stating facts or linking the single page that owns them.
- **FR-005**: Development setup MUST be separated from operation: `CONTRIBUTING.md` holds
  development only; the configuration reference moves to `docs/configuration.md` and the test
  that keeps it complete MUST follow it with no loss of strictness.
- **FR-006**: Image-tag guidance MUST match the ledger's candidate: pin version + digest;
  `latest`, `0` and `0.3` are not reliable today; images up to 0.3.11 carry no signature.
- **FR-007**: `SECURITY.md` MUST state the supported-version policy, the observed availability
  of private vulnerability reporting, a fallback that collects no details, and the
  seven-day acknowledgment as a target whose owner is an open decision.
- **FR-008**: Issue forms MUST carry redaction guidance, ask for version/digest, access mode,
  provider and deployment, and the chooser MUST link only channels that exist.
- **FR-009**: `docs/release/repository-controls.md` MUST record, per #62 control and per
  setting named above, the observed evidence or "not visible", and a disposition.
- **FR-010**: `scripts/check_links.py` MUST verify relative links and anchors offline, run in
  CI via the backend suite, and offer an unauthenticated `--external` mode that never reads a
  token.
- **FR-011**: The CHANGELOG MUST gain version-specific `[Unreleased]` entries for this spec
  and a known-limitations list; `docs/known-limitations.md` MUST hold the current list, each
  item linked to its tracking issue or ledger claim.
- **FR-012**: The operator guide MUST include a fresh-host walkthrough procedure for a second
  person, with the evidence to record; the run itself is owner evidence (one issue) and MUST
  stay unverified in the ledger until recorded.
- **FR-013**: The release ledger MUST gain claims for the operator guide, security reporting,
  the seven-day acknowledgment and the controls review, and MUST update README-LICENSE,
  README-GITEA and README-ETAG-QUOTA evidence to the new wording, with no
  status stronger than the evidence.
- **FR-014**: No product code changes.
- **FR-015**: Every "N checks" count in README, CONTRIBUTING and the operator docs MUST equal
  the registry (the existing count test is extended to those files; CONTRIBUTING said 23).

### Key Entities

- **Operator guide**: the operator's entry point; links focused pages.
- **Control row**: control, source (#62 item or this spec), evidence (endpoint, date, value) or
  "not visible", disposition, owner action.
- **Pending link**: a path a sibling spec will create, the owning spec, accepted only while
  absent.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of relative links and anchors in the published Markdown resolve (link
  check in CI, zero findings).
- **SC-002**: Every README count and catalog row matches the registry (existing tests green).
- **SC-003**: Every one of the 13 operator topics the prompt names (support matrix through
  troubleshooting) has a section in the operator guide; known limitations and getting help are
  sections too.
- **SC-004**: Every #62 control has a row with evidence or "not visible" and a disposition.
- **SC-005**: A second person reaches real results from an empty host using only the docs —
  **owner evidence, recorded unverified until performed**.

## Assumptions

- Spec 013 creates `docs/connecting.md` and spec 014 creates `docs/quickstart.md`; if either
  lands under a different path, the pending list fails loudly once the declared path is
  removed from it, and the parent fixes the link at merge.
- The reviewer's GitHub token is repository-scoped; organization settings and Actions
  settings are not readable from this environment and are recorded as such.
- No Docker daemon is available locally; packaged evidence comes only from CI runs observed
  to pass.
