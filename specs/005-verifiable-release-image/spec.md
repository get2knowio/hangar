# Feature Specification: Verifiable Release Image

**Feature Branch**: `005-verifiable-release-image`

**Created**: 2026-12-15

**Status**: Draft

**Input**: User description: "Specify how a reviewed commit becomes one identifiable GHCR image set. Require backend and frontend checks, OpenAPI and generated TypeScript consistency, an actual production SPA build, packaged browser smoke tests and vulnerability triage. Reconcile locked dependency inputs with CI and image builds. Define a single promotion rule for tag and release events, retries, prereleases, version aliases and latest. Prevent a later rebuild from silently replacing the tested artifact. Record source SHA, release version, manifest and platform digests, SBOM, provenance and signature verification instructions. Prove anonymous pull, verification, migration, health, UI load and restart on each claimed architecture, including linux/amd64 and linux/arm64 if advertised. Show a failed gate prevents promotion and an operator can identify the previous known-good digest. Document any assurance still unavailable and withhold corresponding claims."

**Source**: Notion "Hangar — Before We Announce", prompt 08 ("Ship a verifiable container"). The prompt text in the run brief is authoritative. Reference pointers: `.github/workflows/ci.yml`, `.github/workflows/release.yml`, `deploy/Dockerfile`. Issue to close: **#202** (moving tags resolve to 0.3.6).

## Context

Spec 002 froze the beta promise in `docs/release/ledger.toml`. This spec owns three of its claims: **REL-TAGS** (failed), **REL-CANDIDATE** and **README-IMAGE-MULTIARCH** (both unverified). What was observed on 2026-12-15 at main `0f173cd`:

- **Stale moving tags (#202).** `latest`, `0` and `0.3` resolve to the 0.3.6 image index (`sha256:44449ec0…`), while `0.3.11` is `sha256:fd57a43e…`. Releases v0.3.7–v0.3.11 were published within 12 seconds. `release.yml` triggers on both `push: tags` and `release: published`, its concurrency group is per-ref (so it never serializes across versions), and it applies `latest` to any tag without a hyphen. Whichever run finishes last owns the moving tags.
- **No gate before publish.** `release.yml` builds and pushes straight to the public tags. No test, scan or run of the image happens first.
- **CI never builds the image** and never runs the browser tests. The Dockerfile silently substitutes an empty SPA directory if the frontend build produces nothing, and falls back to `npm install` (unlocked) when there is no lockfile.
- **Locked inputs are ignored.** `backend/uv.lock` exists and is consistent with `pyproject.toml`, but neither CI (`pip install -e '.[dev]'`) nor the image (`pip install ./backend[postgres]`) installs from it, so both resolve fresh at build time. The base images `node:26-slim` and `python:3.14-slim` are referenced by moving tag, not by digest.
- **Version strings disagree.** The package and the SPA say 0.3.11; `hangar.__version__` and the API's reported version say `0.1.0`.
- **No SBOM, provenance or signature** is published.
- **arm64 is built under emulation and never run.**
- **PR #152** (open, "adopt the portfolio Python project standard") rewrites versioning (hatch-vcs), CI (mise tasks, a 3.12/3.14 matrix, a format gate, a coverage floor) and release (a test gate, a GitHub Release, prerelease detection). It is not merged and must not be assumed merged.

## Clarifications

### Session 2026-12-15

Run unattended. Each question was answered with the recommended option and encoded in the requirements below.

- Q: Which event is the single promotion trigger: a pushed version tag or a published GitHub Release? → A: **A pushed version tag.** A published Release no longer triggers anything; the workflow itself creates or updates the GitHub Release as its last step. This removes the double trigger behind #202 and matches PR #152, which also drives the release from the tag push (FR-001, FR-019).
- Q: What makes a commit "reviewed"? → A: The tagged commit **must be reachable from the default branch**, which branch protection only lets change through a reviewed pull request with the Backend and Frontend checks green. A tag on any other commit is refused before anything is built (FR-002).
- Q: How are moving aliases decided when several releases are published at once? → A: **Highest-version-wins, computed from registry state, never by run order.** `latest` follows the highest stable version overall, `MAJOR` the highest stable version in that major line, `MAJOR.MINOR` the highest in that minor line. Promotions are serialized, and every promotion recomputes all aliases from what is actually published, so a slower run for an older version can never pull an alias backwards. Prereleases never move any alias (FR-011, FR-012).
- Q: May a version tag ever be overwritten, for example by a retry that rebuilt the image? → A: **No.** A version tag is written once. If it already exists with a different digest, promotion fails and changes nothing. A retry that finds the same digest is a no-op success. Fixing a bad release means a new version (FR-013).
- Q: How is arm64 proven, given it has never run? → A: On **native arm64 hardware** (a hosted arm64 runner), not under emulation. The set of claimed platforms is declared once; every claimed platform must pass the packaged smoke test before promotion. If arm64 hardware is unavailable, arm64 is removed from the claimed set and from the published image, and the multi-architecture claim is withheld. It is never kept on the strength of a build alone (FR-008, FR-018).
- Q: What signing scheme? → A: **Keyless signing tied to the release workflow's identity**, plus a signed build-provenance attestation. No long-lived signing key exists to store or leak. Verification needs only public tools and no credentials (FR-014).
- Q: What vulnerability threshold blocks promotion? → A: Any **critical or high** finding **that has a fix available** blocks promotion unless it has a triage entry with a justification, an owner and an expiry no more than 90 days out. An expired entry counts as untriaged. Findings without a fix are reported but do not block (FR-010).
- Q: Must the API-to-contract consistency check be exact? → A: Every operation in the OpenAPI contract must exist in the running app, and every app operation must be in the contract **or** in a short, reasoned exception list (the provider-facing webhook receiver and the two OIDC browser redirects). The contract's `/auth/*` operations are served at the root, not under `/api/v1`, and are compared that way. The generated TypeScript types must equal a fresh generation from the contract (FR-006).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - A release tag yields one gated, identifiable image set (Priority: P1)

The release owner pushes a version tag on a reviewed commit. One pipeline run builds the image once, runs every gate against that exact build, and only then publishes the version tag. The published version is traceable to its source revision and to its per-platform digests.

**Why this priority**: Today a tag publishes straight to the public registry with no checks, and the moving tags are wrong. Every other assurance depends on "the tested artifact is the published artifact".

**Independent Test**: Push a version tag on a main commit (or run the documented rehearsal). Confirm that a single run builds once, that every gate references the same digest, and that the version tag resolves to that digest afterwards. Confirm that a tag on a non-main commit, or with a version that disagrees with the package version, is refused before anything is built.

**Acceptance Scenarios**:

1. **Given** a version tag on a commit reachable from main whose package versions match the tag, **When** the release pipeline runs, **Then** it builds one multi-platform image, runs every gate against that digest, and publishes the version tag pointing to that exact digest.
2. **Given** a tag on a commit that is not on main, or a tag that is not a valid version, or a version that disagrees with the backend or frontend package version, **When** the pipeline starts, **Then** it stops before building and states why.
3. **Given** a GitHub Release is published or edited, **When** the event fires, **Then** no build or publication happens.
4. **Given** a promoted version, **When** anyone inspects it, **Then** the version tag, the source revision, the image index digest and each platform digest can be read from the release record and from the image's own labels, and they agree.

---

### User Story 2 - Moving tags always follow the newest release (Priority: P1)

An operator pulling `latest`, `0` or `0.3` gets the newest stable release in that line, even when several releases are tagged within seconds or a run is retried. This is issue #202.

**Why this priority**: The README's default pulls `latest`. Today that is five releases old.

**Independent Test**: Drive the alias rule with recorded scenarios: versions promoted out of order, a burst of tags, a retry of an older version, a prerelease, a new major. Confirm that after each the aliases name the highest stable version of their line and never move backwards.

**Acceptance Scenarios**:

1. **Given** releases 0.3.7 to 0.3.11 are promoted in any order, **When** all runs finish, **Then** `latest`, `0` and `0.3` resolve to 0.3.11's digest.
2. **Given** 0.4.0 is published and then 0.3.12 is promoted, **When** 0.3.12's run finishes, **Then** `0.3` moves to 0.3.12, while `0` and `latest` stay on 0.4.0.
3. **Given** a prerelease such as 0.4.0-rc.1, **When** it is promoted, **Then** only its own version tag is written and the GitHub Release is marked as a prerelease. No alias moves.
4. **Given** a promotion is re-run, **When** the version tag already points at the same digest, **Then** the run succeeds without changing anything. **When** it points at a different digest, **Then** the run fails and changes nothing.

---

### User Story 3 - A failed gate prevents promotion (Priority: P1)

If any check fails (backend or frontend checks, contract consistency, SPA build, locked-input reconciliation, vulnerability triage, or the packaged smoke test on any claimed platform), the release owner sees which one, and nothing public changes: no version tag, no alias, no signature, no release record claiming promotion.

**Why this priority**: A gate that does not block is not a gate. This is the guarantee that makes the rest meaningful.

**Independent Test**: Inspect the pipeline definition to confirm promotion depends on every gate, with no gate allowed to be skipped or ignored. Then run the documented rehearsal with an injected gate failure and confirm the promotion decision never runs.

**Acceptance Scenarios**:

1. **Given** any gate fails, is cancelled or is skipped, **When** the pipeline continues, **Then** the promotion step does not run and the registry's version and alias tags are unchanged.
2. **Given** the rehearsal is started with an injected gate failure, **When** it finishes, **Then** the run shows the failed gate and a skipped promotion decision, and that evidence can be recorded in the ledger.
3. **Given** the pipeline definition, **When** the automated structure test runs, **Then** it fails if any gate is removed from promotion's dependencies, marked as allowed to fail, or bypassed by an "always run" condition.

---

### User Story 4 - Prove the packaged image works on every claimed architecture (Priority: P1)

For each platform the image claims, the image is pulled anonymously by digest on native hardware of that architecture, started on a fresh data volume, and shown to apply its migrations, report healthy, serve the real production UI in a browser, and come back healthy with its data after a restart. When a previous known-good release exists, the same volume is first initialised by that release, proving the upgrade path.

**Why this priority**: The multi-arch claim and the quickstart rest on the image actually running. Today nothing ever runs the image and arm64 has never executed.

**Independent Test**: Run the documented smoke procedure against a candidate digest on an amd64 host and an arm64 host. Confirm each step passes and that the run records the platform digest it exercised.

**Acceptance Scenarios**:

1. **Given** a candidate image digest and a claimed platform, **When** the smoke runs on native hardware of that platform with no registry credentials, **Then** the pull succeeds and the pulled image's platform matches.
2. **Given** a fresh volume, **When** the container starts, **Then** the database is at the latest migration, the health endpoint reports healthy, and the UI loads in a browser with the app shell visible and no failed asset requests.
3. **Given** the container is restarted, **When** it comes back, **Then** it reports healthy again, the UI loads, and the migration state and stored data are unchanged.
4. **Given** a previous known-good release exists, **When** the smoke runs, **Then** the previous release initialises the volume first and the candidate then upgrades it and passes the checks above.
5. **Given** a pull request, **When** CI runs, **Then** the image is built natively for each claimed platform and the same smoke runs against the local build (without publishing anything).

---

### User Story 5 - Anyone can verify what they pulled and find the previous known-good image (Priority: P2)

An operator, with no credentials, can verify that an image was built by Hangar's release workflow from a named commit: check its signature, provenance and SBOM, and read the source revision and digests. During an incident they can identify the previous known-good digest and pin it.

**Why this priority**: Verification and rollback are what make "verifiable" real for the person running it. It is P2 because it builds on the gated, promoted artifact.

**Independent Test**: Follow the verification procedure in the docs against a promoted version, using only public tools and no login. Then follow the rollback procedure to identify the previous known-good digest.

**Acceptance Scenarios**:

1. **Given** a promoted version, **When** the operator runs the documented signature and provenance verification commands, **Then** both succeed and name the release workflow, the tag and the source commit.
2. **Given** a promoted version, **When** the operator reads its release record, **Then** it lists the source SHA, the version, the index digest, each platform digest, where the SBOM and provenance are, the exact verification commands, the gate results, the vulnerability summary and the previous known-good digest for each alias it moved.
3. **Given** an incident with the newest release, **When** the operator follows the rollback procedure, **Then** they can list promoted versions with their digests anonymously and pin the previous known-good digest.
4. **Given** the signing step succeeded, **When** promotion continues, **Then** the signature and attestation are verified anonymously before any tag moves.

---

### User Story 6 - Locked inputs are the same in CI and the image (Priority: P2)

The dependencies that CI tests are exactly the dependencies the image ships: the backend installs from the committed lockfile with verified hashes in both places, the frontend installs from its lockfile in both, and base images and build tools are pinned by digest. A lockfile that has drifted from its manifest fails the build instead of being silently re-resolved.

**Why this priority**: Without this, "CI passed" says little about the image. It is P2 because the gates in Story 1 already block the worst outcomes.

**Independent Test**: Change a dependency range in the backend manifest without re-locking. Confirm CI and the image build both fail with a lock-drift message. Inspect the Dockerfile and confirm every base and tool image is digest-pinned.

**Acceptance Scenarios**:

1. **Given** the backend lockfile is out of date with its manifest, **When** CI or the image build runs, **Then** it fails and says the lock must be refreshed.
2. **Given** the frontend has no lockfile, or the SPA build produces no entry page, **When** the image builds, **Then** the build fails rather than shipping an empty or unlocked UI.
3. **Given** the Dockerfile, **When** it is inspected (automatically), **Then** every `FROM` and every copied tool image is pinned to a digest.

---

### User Story 7 - Unavailable assurances are written down, and their claims withheld (Priority: P3)

A reader can see which assurances Hangar does **not** provide for its image (for example reproducible builds or a formal supply-chain level) and which claims are therefore not made. The ledger reflects only what has been observed.

**Why this priority**: Honest scope is cheaper than a retraction, but it does not change what the image does.

**Independent Test**: Read the image verification document and the release record template. Confirm an "assurances not provided" list exists, and that no claim elsewhere (README, release notes) asserts one of them.

**Acceptance Scenarios**:

1. **Given** the verification document, **When** read, **Then** it lists each unavailable assurance and states the claim that is withheld because of it.
2. **Given** the ledger, **When** reviewed, **Then** no claim this spec owns is `verified` without a real run recorded against a digest, and each missing run has exact owner steps.

### Edge Cases

- **Several tags pushed at once** (the #202 burst): promotions serialize; each recomputes aliases from published state; the end state is the highest version regardless of finishing order. A promotion that the queue cancels is visible as cancelled and is re-run; re-running is safe.
- **Retry after a partial failure** (for example the signature succeeded but a tag write failed): re-running converges. Steps already done are verified and skipped; nothing that was done is redone differently.
- **A re-run of the build job** produces a new digest. If the version tag already exists for an older digest, promotion refuses; the tested-and-published artifact is never silently replaced.
- **A tag is deleted and re-pushed on a different commit**: the version tag in the registry already exists, so promotion refuses. A new version number is required.
- **Prerelease forms**: both `v1.2.0-rc.1` and `v1.2.0rc1` are prereleases. A tag that is neither a stable nor a prerelease version (for example `v1.2`, `release-1`) is refused.
- **The arm64 runner is unavailable**: the arm64 smoke cannot pass, so promotion is blocked. The documented remedy is to remove arm64 from the claimed platforms (and withhold the claim), never to skip the smoke.
- **The registry is read-only or unreachable during promotion**: promotion fails visibly; no partial alias state is reported as success. The post-promotion check re-reads the registry and fails if any tag does not resolve to the promoted digest.
- **A triage entry expires**: the finding becomes untriaged and blocks the next promotion until it is fixed or re-triaged with a new justification.
- **Pull request from a fork**: CI builds and smokes the image locally without registry write access or signing; nothing is published.
- **Legacy images (0.3.x before this spec)** carry no signature or provenance. They are listed as unverified legacy, not as known-good.

## Requirements *(mandatory)*

### Functional Requirements

**Trigger and source binding**

- **FR-001**: Publication MUST be triggered only by pushing a version tag of the form `vMAJOR.MINOR.PATCH` with an optional prerelease suffix (`-rc.1` or `rc1` style). Published or edited GitHub Releases, branch pushes and pull requests MUST NOT publish anything. A manually started run MAY rehearse the pipeline but MUST NOT publish version tags, aliases, signatures or Releases.
- **FR-002**: Before building, the pipeline MUST refuse a tag whose commit is not reachable from the default branch, or whose name is not a valid version.
- **FR-003**: The tag's version MUST equal the backend package version and the frontend package version, and the running image MUST report the same version through its API. A mismatch MUST stop the run before promotion. Where a package version is derived from the tag itself (as under PR #152), that source is consistent by construction and the running-image check still applies.

**Build once, gate everything**

- **FR-004**: Each run MUST build the image exactly once, for all claimed platforms, and publish it only as an unpromoted candidate reference that no other run can overwrite. Every gate and the promotion MUST reference that build by digest.
- **FR-005**: The release MUST be gated on the same backend checks (lint, type-check, tests, ledger check) and frontend checks (lint, type-check, production build, unit tests) that pull requests run. The definitions MUST be shared, not copied, so the two cannot drift.
- **FR-006**: A contract-consistency gate MUST fail when the generated frontend types differ from a fresh generation from the OpenAPI contract, when a contract operation does not exist in the running app, or when an app operation is neither in the contract nor in the reasoned exception list.
- **FR-007**: The image build MUST produce the production SPA; a missing frontend lockfile or a build without an entry page MUST fail the image build. The packaged smoke MUST load that UI in a browser.
- **FR-008**: For every claimed platform, a packaged smoke gate MUST run on native hardware of that architecture and prove, with no registry credentials: anonymous pull by digest; platform match; startup on a fresh volume with migrations at head; health; browser UI load with the app shell visible and no failed asset requests; restart with health, UI and data intact; and, when a previous known-good stable release exists, an upgrade from it on the same volume. The claimed platform list MUST be declared in exactly one place.
- **FR-009**: Backend dependencies MUST be installed from the committed lockfile with hash verification in both CI and the image, and a lockfile out of date with its manifest MUST fail both. Frontend dependencies MUST be installed from the committed lockfile in both. Every base image and copied tool image MUST be pinned by digest, and an automated test MUST enforce it.
- **FR-010**: A vulnerability gate MUST scan the candidate image and fail on any critical or high finding with an available fix, unless a triage entry with an identifier, justification, owner and an expiry no more than 90 days after it was recorded covers it. Expired entries MUST count as untriaged. The full report MUST be kept with the run, and a summary MUST go in the release record.

**Promotion rule**

- **FR-011**: Promotion MUST run only when every gate has succeeded. A failed, cancelled or skipped gate MUST leave version tags, aliases, signatures and Releases unchanged.
- **FR-012**: Promotions MUST be serialized across all versions. Each promotion MUST write its version tag and then recompute every alias from the set of promoted stable versions: `latest` names the highest stable version, `MAJOR` the highest in its major line, `MAJOR.MINOR` the highest in its minor line. An alias MUST NOT move to a lower version. Prereleases MUST NOT move any alias. Aliases MUST be written by referencing the promoted digest, never by rebuilding.
- **FR-013**: A version tag MUST be immutable once written. If it exists with the same digest, promotion is a no-op success; with a different digest, promotion MUST fail without writing anything. Re-running a failed or cancelled run MUST be safe and MUST converge.
- **FR-014**: Before any tag is written, the promoted digest MUST be signed with a keyless signature bound to the release workflow identity and the tag, and MUST carry a signed build-provenance attestation and an SBOM. Signature and attestation MUST be verified anonymously, on each claimed platform's runner, before any tag moves.
- **FR-015**: After promotion, the pipeline MUST re-read the registry and fail if the version tag or any alias it moved does not resolve to the promoted digest.

**Records, verification and rollback**

- **FR-016**: Each promotion MUST produce a release record (machine-readable and human-readable) with: source SHA, tag, version, prerelease flag, index digest, each platform digest, SBOM and provenance locations, exact signature/provenance/SBOM verification commands, gate results, vulnerability summary, the aliases moved, and each moved alias's previous digest. The record MUST be attached to the GitHub Release and kept as a run artifact.
- **FR-017**: The project MUST document, for operators with no credentials: how to verify signature, provenance and SBOM; how to list promoted versions and their digests; how to identify the previous known-good digest; and how to roll back by pinning a digest.
- **FR-018**: The verification document and release record MUST list the assurances not provided (at least: reproducible builds, a formal supply-chain level, signed SBOM, VEX, legacy pre-pipeline images) and the claim withheld for each. A platform not proven by the packaged smoke MUST NOT be published or advertised.

**Proof, reconciliation and tracking**

- **FR-019**: The pipeline's structure MUST be pinned by an automated test that fails if: a non-tag event can publish; the promotion is not downstream of every gate; a gate may fail or be skipped without blocking; the concurrency group is per-ref; or a job has broader permissions than it needs.
- **FR-020**: A rehearsal mode MUST be able to inject a gate failure so that "a failed gate prevents promotion" can be shown on a real run without publishing anything.
- **FR-021**: The fix for #202 MUST be documented with the exact owner step to re-point the live aliases, because that needs registry write access. REL-TAGS MUST stay `failed` until the corrected aliases are observed.
- **FR-022**: The spec and the ledger's `pending` entry for #152 MUST record how this design reconciles with PR #152 and list each point where the two would conflict.
- **FR-023**: The ledger MUST be updated: REL-TAGS, REL-CANDIDATE and README-IMAGE-MULTIARCH get their new implementation pointers, missing proof and owner steps; new claims cover the promotion rule, gate-blocks-promotion, SBOM, provenance, signature, locked inputs and the packaged smoke. No claim is set `verified` without a real run bound to a digest.
- **FR-024**: Each job MUST request only the permissions it needs; registry write, signing identity and release-write permissions MUST be limited to the promotion jobs.

### Key Entities

- **Release tag**: the pushed `v…` tag; it names the version and the source commit.
- **Candidate**: one multi-platform image build, published under a unique, unpromoted reference, identified by its index digest and per-platform digests.
- **Gate**: a check that must succeed against the candidate before promotion (backend, frontend, contract, lock reconciliation, vulnerability triage, packaged smoke per platform).
- **Promotion**: the serialized act that signs and attests the candidate, writes its immutable version tag, and recomputes the aliases.
- **Alias**: a moving tag (`latest`, `MAJOR`, `MAJOR.MINOR`) that always names the highest promoted stable version in its line.
- **Release record**: the per-version document binding tag, source SHA, digests, attestations, verification commands, gate results and previous known-good digests.
- **Triage entry**: a justified, owned, expiring exception for one vulnerability identifier.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of published version tags produced by the new pipeline resolve to a digest that passed every gate, including the packaged smoke on every claimed platform.
- **SC-002**: For every recorded ordering scenario (out-of-order, burst, retry, prerelease, new major, older line patch), the alias rule produces the highest stable version per line and never moves an alias backwards (100% of scenarios).
- **SC-003**: Zero events other than a version-tag push can publish an image, write an alias, sign, or create a Release.
- **SC-004**: An operator with no credentials can verify a promoted image's signature and provenance and identify the previous known-good digest in under 10 minutes using only the documented steps.
- **SC-005**: When any gate fails in a rehearsal, the promotion decision is skipped in 100% of runs and the registry is unchanged.
- **SC-006**: The backend lockfile, frontend lockfile, base images and build-tool images used by the image are the same ones CI uses or checks, and 100% of `FROM`/copied images are digest-pinned.
- **SC-007**: Each claimed platform has a packaged smoke run recorded against its platform digest before the multi-architecture claim is marked verified.

## Assumptions

- **No Docker daemon or registry write access in the authoring environment.** Workflows and scripts are written to run in GitHub Actions or on an owner machine. Their syntax and their pure logic are validated here; every packaged or real-run proof stays `unverified` in the ledger with exact steps.
- **GitHub-hosted arm64 runners** (`ubuntu-24.04-arm`) are available to this public repository. If not, FR-008 and FR-018 apply: arm64 is withdrawn from the claimed set rather than kept unproven.
- **The GHCR package is public**, so anonymous pulls of candidates and releases work. A private package makes the anonymous-pull gate fail, which is correct.
- **Branch protection on main** requires a reviewed pull request with the Backend and Frontend checks, so reachability from main stands for "reviewed". This spec does not change branch protection.
- **Releases are cut by pushing a tag.** The workflow creates the GitHub Release; maintainers stop creating Releases by hand before tagging (doing so is harmless but no longer publishes).
- **Remediating the live #202 tags** needs a registry write: either the next release through this pipeline, or a one-off owner command. Neither can be performed or observed here.
- **Vulnerability scanning** uses a widely used open-source scanner run in CI; the exact tool is a plan decision.
- **The FastAPI version string** change is a one-line touch in `main.py`, a file owned by spec 003; it is limited to that line and its import and reported as a cross-spec touch.

### Reconciliation with PR #152 (open, not assumed merged)

This design is written against current main and stays valid if #152 merges. Where the two meet:

| Area | This spec | PR #152 | Compatible? / conflict |
|---|---|---|---|
| Trigger | Tag push only; `release: published` removed | Keeps both `push: tags` and `release: published` | **Conflict**: #152 keeps the double trigger behind #202. Resolve to tag-push only. |
| Concurrency | One global, serialized promotion group | Per-ref `release-${{ github.ref }}` | **Conflict**: resolve to the global group. |
| Test gate | Release calls the shared CI workflow (reusable) | Inline `test` job running `mise run check` | **Conflict (text)**: keep one gate. If #152 merges, `ci.yml` keeps `workflow_call` and its jobs become the mise tasks; release still calls it. |
| CI job layout | `Backend` / `Frontend` jobs, lock-based install, contract step | `backend-matrix` (3.12/3.14) + version-free `Backend` gate, mise tasks | **Conflict (text)** in `ci.yml`: keep #152's layout, add `workflow_call`, keep the lock-drift and contract steps as mise tasks or steps. |
| Prerelease detection | Shared classifier script, both `-rc.1` and `rc1` forms | Inline regex in a `tag` job, same forms | Compatible in behavior; keep one classifier. |
| `latest` rule | Highest stable version wins | `latest` for any non-prerelease tag | **Conflict**: #152's rule repeats #202 under a burst. Keep highest-wins. |
| GitHub Release | Created/updated by the promotion job, with the release record | Separate `github-release` job | **Conflict (text)**: keep one job; attach the record. |
| Version source | Gate checks tag = static `pyproject` version = `package.json` version = running app | hatch-vcs dynamic version; `__init__.py` reads package metadata | Compatible: the static check is skipped when the version is dynamic; the running-app check still applies. `__init__.py` change is the same in both (text conflict only). |
| Dockerfile | Digest-pinned bases; lock export with hashes; uv pinned by digest | New wheel-build stage copying `.git` for hatch-vcs; uv by tag | **Conflict (text)**: keep #152's wheel stage, install its runtime deps from the lock export, and keep digest pins. |
| `.dockerignore` | Unchanged for `.git` | Stops ignoring `.git` | Compatible. |
| Dev deps | Lock export with `--all-extras` (dev is an extra on main) | Dev moves to dependency groups | Compatible: export includes groups by default; adjust flags if #152 merges. |

## Dependencies

- Spec 002's ledger format and `scripts/release_ledger.py` (L001–L018), unchanged.
- Spec 003 owns `main.py`; this spec touches only the API version line.
- Spec 011 owns the README rewrite; this spec changes the README only if a statement about the image becomes false.
