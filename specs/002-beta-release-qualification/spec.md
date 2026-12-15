# Feature Specification: Beta Release Qualification Plan & Evidence Ledger

**Feature Branch**: `002-beta-release-qualification`

**Created**: 2026-12-15

**Status**: Draft

**Input**: User description: "Specify a release qualification plan for Hangar. Compare the latest release, registry manifest and selected main SHA. Trace SC-001 through SC-010 and every README promise to a user journey, implementation, existing test and missing proof. Separate GitHub.com App, PAT, GHES, GHEC data residency and Gitea. Record tested combinations of provider version, permission level, access mode, database and CPU. Classify each as supported, experimental or deferred. Document what a user loses outside the supported set. Create a reusable ledger with claim, owner, revision and digest, environment, repeatable steps, expected and observed result, dated evidence, status and linked follow-up. Distinguish mocked, packaged and real-provider results. Reconcile pending dependency work and #152 without assuming a merge. Finish when every launch claim has a test and owner, all unverified rows are visible and the minimum beta scope has a recorded decision."

**Source**: Notion "Hangar — Before We Announce · Release Readiness & 13 Spec Prompts", prompt 01 ("Freeze the beta promise and evidence ledger"). This is the first spec in that batch; prompts 02–13 consume the ledger this spec creates.

## Context

Hangar is about to be announced as a public beta. Before that, the project needs one honest, inspectable answer to "what exactly are we promising, and what proves it?" Today that answer is scattered and partly contradicted by the artifacts people can actually download. Facts observed while writing this spec (2026-12-15):

- The newest GitHub release is **v0.3.11**, but the default branch is **55 commits ahead** of it (main at `5ebdb6492a7a`).
- In the public image registry, the `latest`, `0.3` and `0` tags all resolve to the **0.3.6** image, not 0.3.11. Five releases were published within twelve seconds of each other and the moving tags ended up on an older build. A user who follows the README's default pulls a five-release-old image.
- The README advertises a **31-check** catalog; the shipped catalog defines **32** checks.
- The README calls Gitea "designed-for" in one paragraph and "a first-class provider" in another.
- The README presents the quickstart as needing "no source checkout", but its command references a file that only exists in a checkout.
- The example deployment file does not forward several documented settings, including the user/group allowlists for both authentication modes, so restrictions an operator configures can be silently ignored.
- "Mark merged" records a fix from local state alone, so a passing score can be produced without evidence from the provider.
- The integration tests named "live" and "performance" run against mocked HTTP and an in-process API, not a real provider or an installed image.
- An open dependency-standard PR (#152) would change versioning, CI gates and release behavior, and about thirty open dependency-update PRs are pending. None of these may be assumed merged.

None of this is a defect that this spec fixes. This spec makes all of it **visible, owned and tracked** so that the later specs (02–13) and the final go/no-go decision work from the same record.

## Clarifications

### Session 2026-12-15

Run unattended. Each question was answered with the recommended option and encoded below.

- Q: Who can make the minimum-beta-scope decision, given this pipeline runs unattended? → A: The decision is recorded as **adopted** from the maintainer's own readiness review (owner `@pofallon`, dated 2026-12-15). It is **ratified by merging this spec's PR**, which mirrors the constitution's "adopted when the PR merges" rule. Any later change requires a new dated decision entry (FR-019, FR-020).
- Q: Is the human-readable view hand-maintained or generated from the machine-checkable source? → A: **Generated.** The consistency check also fails when the committed view is out of date with the source, so the two cannot drift (FR-015, FR-016).
- Q: How granular is "every README promise"? → A: One claim per distinct, testable statement in each README section. The check catalog is covered by claims about its **count, tiers, degradation and override behavior**, not one claim per check. The per-check inventory belongs to spec 05 (FR-005).
- Q: Does this spec file new GitHub issues for the gaps it surfaces, or only link to later specs? → A: Link the later "Before We Announce" spec (02–13) that owns the gap. File a new issue only for gaps that **no later spec owns**, or that are **live user-facing defects today**: the moving registry tags resolving to 0.3.6 qualifies (FR-022).
- Q: How is evidence from reading code, docs or registry metadata classified, since it is none of mocked, packaged or real-provider? → A: As a fourth class, **inspection**. It can support contradicted and failed statuses, and verification only of claims about artifacts or documents (FR-007, research R5). (Added by analyze remediation A1.)
- Q: Must the support matrix and the scope decision reference ledger entries by identifier, and must those references be checked? → A: **Yes.** Matrix rows and gating items reference claim identifiers, and the consistency check fails on any reference to an identifier that does not exist (FR-010, FR-015, FR-019).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Know exactly which artifact is the release candidate (Priority: P1)

The release owner needs to know, before qualifying anything, which source revision and which published image digest a public-beta user would actually receive, and whether the release, the registry tags and the default branch agree.

**Why this priority**: Every other piece of evidence is meaningless if it was gathered against a different artifact than the one users pull. The registry mismatch found above shows this is a live risk today.

**Independent Test**: Follow the documented candidate-comparison procedure from a clean machine with no credentials. Confirm that it produces the latest release tag and its commit, the digest behind every public moving tag, the main revision and the commit distance between them. Confirm that it flags any moving tag that does not point at the latest release.

**Acceptance Scenarios**:

1. **Given** the public repository and registry, **When** the release owner follows the comparison procedure, **Then** they get a dated record of release tag → commit, version tag → image digest (per platform), each moving tag → image digest, and main → commit, plus the number of commits main is ahead of the release.
2. **Given** a moving tag (`latest`, major, or major.minor) that resolves to a different digest than the latest release, **When** the comparison is recorded, **Then** the mismatch is shown as a failed row with an owner and a linked follow-up. It must not be silently corrected in the record.
3. **Given** the comparison is repeated after a new release, **When** the record is updated, **Then** the previous comparison stays in history and the candidate pointer moves to the new revision/digest.

---

### User Story 2 - Trace every launch claim to proof (Priority: P1)

A reviewer (operator, product or security) needs to see, for every public promise Hangar makes, the user journey it describes, where it is implemented, what existing test covers it, what kind of evidence that test is (mocked, packaged image, or real provider), and what proof is still missing.

**Why this priority**: The announcement may only promise what is proven. This traceability is the core of the deliverable, and it is what lets reviewers say "hold" or "go" on specific claims rather than on impressions.

**Independent Test**: Pick any success criterion SC-001 through SC-010 from spec 001, or any promise in the README. Find its entry in the ledger and confirm that it names a journey, an implementation location, the existing tests (or explicitly "none"), the evidence class of each, the missing proof, an owner and a status.

**Acceptance Scenarios**:

1. **Given** spec 001's success criteria SC-001 through SC-010, **When** the ledger is reviewed, **Then** each one has at least one ledger entry.
2. **Given** every promise in the README (product claims, provider claims, security posture, catalog claims, the quickstart), **When** the ledger is reviewed, **Then** each promise has a ledger entry, and a promise that the current artifacts contradict is recorded with status "contradicted" and the observed contradiction. It is not recorded as verified or merely unverified.
3. **Given** an entry whose only supporting test uses mocked provider HTTP, **When** a reviewer reads it, **Then** the evidence is labelled "mocked", and the entry cannot carry a "verified" status for a claim that requires real-provider or packaged-image proof.
4. **Given** a claim with no test at all, **When** the ledger is reviewed, **Then** that gap is visible: the test field says so explicitly, the status is "unverified", and a follow-up is linked.

---

### User Story 3 - A support matrix that separates each provider path (Priority: P1)

An operator deciding whether Hangar fits their environment needs to see each provider path listed separately: GitHub.com via GitHub App, GitHub.com via personal access token, GitHub Enterprise Server, GitHub Enterprise Cloud with data residency, and Gitea. Each path needs its own record of the combinations that were actually tested (provider version, permission level, access mode, database, CPU architecture) and a classification of supported, experimental or deferred.

**Why this priority**: The README currently presents all of these as equally available. A beta that silently fails for half of them damages trust more than a narrow, honest scope.

**Independent Test**: For each of the five provider paths, open the matrix and confirm that it shows tested combinations (or none), a classification, the evidence behind the classification, and what a user loses when outside the supported set.

**Acceptance Scenarios**:

1. **Given** the support matrix, **When** an operator reads it, **Then** each of the five provider paths appears as its own row group and is never merged with another.
2. **Given** a combination with no recorded real-provider or packaged evidence, **When** it is classified, **Then** it cannot be "supported". It is "experimental" (implemented and testable but unproven) or "deferred" (not offered for the beta).
3. **Given** any classification other than "supported", **When** an operator reads it, **Then** the matrix says in plain language what they lose or risk on that path (for example "scores for alert-based checks show unknown", or "no evidence this path works against a real server").
4. **Given** a tested combination, **When** it is recorded, **Then** it names the provider version (or "hosted, as of <date>"), the permission level (read-only or write), the access mode (disabled-loopback, forward-auth or OIDC), the database (SQLite or Postgres) and the CPU architecture (amd64 or arm64).

---

### User Story 4 - A reusable evidence ledger the later specs append to (Priority: P2)

Maintainers working on specs 02–13 need one ledger format they can add evidence to without redesigning it, and a check that rejects malformed or dishonest entries (for example "verified" with no dated evidence, or no owner).

**Why this priority**: Without a shared, validated format, each later spec invents its own evidence notes and the final decision has nothing consistent to aggregate. It is P2 because the first population (Stories 1–3) delivers value even before reuse is proven.

**Independent Test**: Add a new claim using only the documented ledger procedure. Confirm that the automated consistency check accepts it. Then deliberately break it (remove the owner, mark it verified without evidence, give it an unknown status or evidence class) and confirm that the check rejects each break with a message that names the claim and the problem.

**Acceptance Scenarios**:

1. **Given** the ledger, **When** any entry is inspected, **Then** it carries: claim, owner, revision and digest under test, environment, repeatable steps, expected result, observed result, dated evidence, evidence class, status and linked follow-up.
2. **Given** an entry marked "verified", **When** the consistency check runs, **Then** it fails unless the entry has a non-empty observed result, at least one dated evidence item, and a concrete revision (and image digest whenever the evidence class is "packaged" or "real-provider").
3. **Given** an entry that is not verified, **When** the consistency check runs, **Then** it fails unless the entry links a follow-up (an issue or a later spec in the batch).
4. **Given** the project's normal automated test run, **When** a contributor changes the ledger, **Then** the consistency check runs as part of that run, so a malformed ledger cannot merge.

---

### User Story 5 - A recorded minimum-beta-scope decision (Priority: P2)

The project owner needs a written decision that names the minimum scope the beta will promise, with the rationale, the claims it depends on, what is explicitly excluded, and who decided it and when, so that later specs qualify against a fixed target instead of a moving one.

**Why this priority**: Without a frozen promise, qualification never ends, and the announcement drifts toward whatever happened to work. It is P2 only because it depends on Stories 1–3 for its inputs.

**Independent Test**: Open the decision record and confirm that it names the included scope, the excluded/deferred scope, the gating claims (each linked to a ledger entry), the decision owner, the date and the revision of the ledger it was made against.

**Acceptance Scenarios**:

1. **Given** the decision record, **When** a reviewer reads it, **Then** every included capability maps to one or more ledger entries, and the record states that the beta may not be announced while any gating entry is not "verified".
2. **Given** a capability in the README that is not in the beta scope, **When** the decision record is read, **Then** that capability is listed as experimental or deferred with what users lose, and the README discrepancy is tracked as a follow-up.

---

### User Story 6 - Pending work is reconciled, not assumed (Priority: P3)

The release owner needs to see how in-flight changes (PR #152, the portfolio Python project standard, and the open dependency-update PRs) would affect claims, so that evidence gathered before or after they merge is attributed to the right revision.

**Why this priority**: It prevents evidence from being silently invalidated by a merge. It is P3 because it is bookkeeping on top of the ledger rather than a new capability.

**Independent Test**: Open the pending-work section and confirm that #152 and the dependency-update backlog are each listed with their current state (open, not merged), the claims they would affect, and the rule for re-qualifying those claims if they merge.

**Acceptance Scenarios**:

1. **Given** PR #152 is open, **When** the ledger is reviewed, **Then** no entry's evidence is attributed to #152's revision, and the entries #152 would affect (versioning, release gates, CI gates, coverage, supported Python range) are flagged for re-qualification on merge.
2. **Given** a dependency-update PR merges after evidence was recorded, **When** the candidate revision changes, **Then** the rule in the ledger procedure says which evidence classes must be re-run (packaged and real-provider evidence is always tied to a digest and does not carry over to a new digest).

---

### Edge Cases

- **A moving tag disagrees with the release** (observed today: `latest` = 0.3.6): recorded as a failed row against the release-integrity claim. The ledger never "fixes" it by editing what was observed.
- **The registry cannot be reached anonymously, or a tag is missing**: the comparison records the failure as the observation, with status "unverified". It never infers a digest.
- **A README promise is ambiguous or self-contradicting** (Gitea "designed-for" vs "first-class"): recorded as a single claim with status "contradicted", quoting both statements and linking a follow-up. It is not split into one passing and one failing claim.
- **A claim is covered by a test that exercises a different layer than the claim** (an API-timing test for a browser-load claim): the evidence class and the missing proof make the gap explicit. The status cannot be "verified".
- **Evidence was recorded against a revision that is no longer the candidate**: the entry stays, its revision shows it is stale, and its status cannot be "verified" for the new candidate until re-run.
- **An owner leaves or is unassigned**: an entry with no owner fails the consistency check.
- **A provider path has no account or server available to the team**: the path is classified "deferred" (or "experimental" if implemented and mock-tested). The reason is recorded as the missing proof.
- **Secrets or private names in evidence**: evidence must be sanitized. Tokens, private repository names, internal hostnames and personal data never appear in the ledger. Where an artifact would contain them, the ledger records a sanitized summary plus where the private original is kept.

## Requirements *(mandatory)*

### Functional Requirements

**Candidate comparison**

- **FR-001**: The project MUST document a repeatable, credential-free procedure that compares the latest published release (tag and commit), the registry manifest digests for that version tag and for every moving tag (`latest`, major, major.minor) per platform, and a selected default-branch revision, including the commit distance between release and default branch.
- **FR-002**: The comparison result MUST be recorded in the ledger with its date. Any moving tag that does not resolve to the latest release's digest MUST appear as a failed observation against the release-integrity claim, with an owner and a follow-up.
- **FR-003**: The ledger MUST name exactly one current release candidate (a source revision, plus an image digest once one is promoted). It MUST keep earlier candidates as history rather than overwriting them.

**Claim traceability**

- **FR-004**: The ledger MUST contain at least one entry for each of spec 001's success criteria SC-001 through SC-010.
- **FR-005**: The ledger MUST contain an entry for every distinct promise in the README, including the provider list, enterprise hosting variants, the check-catalog count and tiers, the remediation tiers, `.hangar.json` behavior, the security-posture statements, the multi-architecture image, and the quickstart.
- **FR-006**: Each entry MUST name the user journey it describes, the implementation location(s), the existing test(s) that cover it (or an explicit statement that none exist), the evidence class of each test, and the proof still missing.
- **FR-007**: Evidence MUST be classified as exactly one of: **mocked** (provider or network faked in-process), **packaged** (run against a built and published image), **real-provider** (run against a real provider account or server), or **inspection** (reading code, docs or public artifact metadata without running the product). Results of different classes MUST NOT be presented as interchangeable. Inspection evidence may establish a contradiction or failure, but it may verify only claims that are themselves about artifacts or documents.
- **FR-008**: A promise that current artifacts contradict MUST be recorded with status **contradicted**, quoting the promise and the contradicting observation.

**Support matrix**

- **FR-009**: The project MUST publish a support matrix with a separate section for each provider path: GitHub.com via GitHub App, GitHub.com via personal access token, GitHub Enterprise Server, GitHub Enterprise Cloud with data residency, and Gitea.
- **FR-010**: Each matrix row MUST record the tested combination: provider version (or hosted-service date), permission level (read-only or write), access mode (disabled-loopback, forward-auth or OIDC), database (SQLite or Postgres) and CPU architecture (amd64 or arm64). A row MUST link to the ledger entries that evidence it.
- **FR-011**: Each provider path and combination MUST be classified **supported**, **experimental** or **deferred**. "Supported" requires at least one verified packaged or real-provider ledger entry for that exact combination. "Experimental" means implemented, with no such evidence yet. "Deferred" means not offered in the beta.
- **FR-012**: For every path or combination that is not supported, the matrix MUST state in plain language what a user loses or risks there.

**Ledger format and integrity**

- **FR-013**: Every ledger entry MUST carry: a stable claim identifier, the claim text, its source (spec SC, README section, or other), owner, revision and image digest under test, environment, repeatable steps, expected result, observed result, dated evidence, evidence class, status and linked follow-up.
- **FR-014**: Status MUST be exactly one of: **verified**, **unverified**, **failed**, **contradicted**. Every entry MUST start as unverified unless evidence recorded under this spec supports another value.
- **FR-015**: The ledger MUST be machine-checkable. An automated consistency check, run as part of the project's normal test run, MUST reject the ledger when: an entry lacks an owner; a status or evidence class is outside the allowed values; a verified entry lacks an observed result, dated evidence or a revision; a verified packaged or real-provider entry lacks an image digest; a non-verified entry lacks a follow-up; a claim identifier is duplicated; any of SC-001 through SC-010 has no entry; a support-matrix row or scope-decision gating item references a claim identifier that does not exist; a "supported" matrix row has no verified packaged or real-provider entry; or the committed human-readable view differs from what the source generates. Each rejection MUST name the claim and the rule it broke.
- **FR-016**: All unverified, failed and contradicted entries MUST be visible in a single human-readable view, grouped by status, without the reader having to run anything.
- **FR-017**: The ledger procedure MUST document how a later spec adds or updates an entry, including the rule that packaged and real-provider evidence is bound to a digest and must be re-run when the candidate digest changes.
- **FR-018**: Ledger content MUST NOT contain credentials, tokens, private repository names, internal hostnames or personal data. The procedure MUST say how to record sanitized evidence.

**Decision and reconciliation**

- **FR-019**: The project MUST record a minimum-beta-scope decision naming the included capabilities, the excluded or deferred capabilities with what users lose, the gating ledger entries, the decision owner, the date, and the ledger revision it was made against.
- **FR-020**: The decision MUST state that announcement is blocked while any gating ledger entry is not verified, and that scope may only be reduced by recording a new dated decision. It may not be reduced by editing entries.
- **FR-021**: The project MUST record the state of PR #152 and of the open dependency-update PRs as observed (never assumed merged), the claims each would affect, and the re-qualification rule that applies if they merge.
- **FR-022**: Every gap this spec surfaces (missing proof, contradiction, failed observation) MUST link a follow-up: either an existing issue, a newly filed issue, or the later "Before We Announce" spec (02–13) that owns it.

### Key Entities

- **Release Candidate**: the specific source revision, and once promoted the image digest(s), that the qualification applies to. It has a history of earlier candidates.
- **Claim**: one public promise or success criterion, with a stable identifier, the text, where it was made, and the journey it describes.
- **Evidence Item**: one dated observation supporting or refuting a claim. It has an evidence class (mocked, packaged, real-provider), the environment, the steps, the expected vs observed result, and the revision/digest it ran against.
- **Ledger Entry**: a claim plus its owner, implementation pointers, existing tests, missing proof, evidence items, status and follow-up.
- **Support-Matrix Row**: one provider path × tested combination (provider version, permission level, access mode, database, CPU), with classification, linked ledger entries and the "what you lose" statement.
- **Scope Decision**: a dated, owned record of what the beta promises, what it excludes, and which ledger entries gate the announcement.
- **Pending Change**: an open PR or backlog item, its observed state, and the claims it would affect.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of spec 001's success criteria (SC-001 through SC-010) and 100% of the README's distinct promises have a ledger entry with an owner and a status.
- **SC-002**: 100% of ledger entries name at least one existing test, or explicitly state that none exists. Every entry that is not verified links a follow-up.
- **SC-003**: Each of the five provider paths has its own support-matrix section with a classification and a "what you lose" statement. Zero paths are classified "supported" without verified packaged or real-provider evidence.
- **SC-004**: A reviewer can list every unverified, failed and contradicted claim from one page in under two minutes, without running anything.
- **SC-005**: The automated consistency check rejects 100% of the documented malformed-entry cases (missing owner, verified without evidence, invalid status or evidence class, missing follow-up, duplicate identifier, missing SC entry), and runs on every proposed change to the ledger.
- **SC-006**: A second person can repeat the candidate comparison from the documented steps, with no credentials and no private instructions, and reach the same digests on the same date.
- **SC-007**: A minimum-beta-scope decision exists with an owner, a date, the ledger revision and a gating list, and every gating item resolves to a ledger entry.

## Assumptions

- **Owner**: Hangar is a single-maintainer project (CODEOWNERS: `@pofallon`). Every entry's owner defaults to that maintainer. The ledger also records the reviewer role from the readiness review's decision checklist (release, operator, product, security or launch owner) so the roles stay distinct even while one person holds them.
- **Evidence gathered by this spec** is limited to what can be observed from public sources and the repository without live provider credentials: the candidate comparison, artifact inspection, and the classification of existing tests. Real-provider and packaged runs belong to the later specs (03, 04, 06, 08–10, 13), and their entries start unverified.
- **Minimum beta scope**: the decision adopts the readiness review's proposal as its starting point: self-hosters, Docker Compose, SQLite, GitHub.com, a read-only path, one proven authenticated deployment and one real content fix via PR. Gitea is qualified independently. Managed hosting, multi-user roles, new providers and automatic fleet-wide changes are deferred. The maintainer may revise it by recording a new dated decision.
- **Format**: the ledger lives in the repository next to the specs, under version control, so evidence history is the repository history. A human-readable view and a machine-checkable source are both kept in the repository. The planning phase chooses the exact formats.
- **No product behavior changes** are in scope. Defects this spec surfaces (registry tags, README count, Compose forwarding, "Mark merged") are tracked as follow-ups owned by later specs or issues, not fixed here.
- **Registry access**: the public image registry can be read anonymously. If it cannot, that fact is itself recorded as a failed observation.
- **Pending work**: PR #152 and the open dependency-update PRs stay open during this spec. Their state is recorded as of the comparison date.
