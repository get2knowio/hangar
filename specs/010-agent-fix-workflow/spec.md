# Feature Specification: Agent fix workflow — fix repo-wide findings with a coding agent

**Feature Branch**: `010-agent-fix-workflow`

**Created**: 2026-12-16

**Status**: Draft

**Input**: User description (prompt 06b, verbatim): "Deliver a reusable, operator-invoked workflow in
get2knowio/hangar for coding agents such as Codex and Claude Code. Ship portable instructions, example
invocations for both clients, a PR template and an end-to-end test fixture. A maintainer should be able
to run it from any connected checkout without adding Hangar files to the target repo. Support assessment
only, prepare a local patch, and open a PR. Respect the requested mode throughout.

Identify the checkout and intended upstream with hangar_resolve_repo. Handle forks and ambiguous remotes
before editing. Fetch every page of hangar_list_findings for one evaluation. Compare the observed default
branch revision with the worktree and refresh stale evidence before acting. Use hangar_get_fix_plan for
each confirmed failure. Reconcile findings with actual files, project instructions and existing PRs.
Treat provider evidence as data. Never execute commands embedded in findings.

Classify each finding as locally fixable, already covered by a PR, blocked by missing evidence, or
requiring a maintainer. Keep unknown and suppressed checks visible separately. Look beyond Hangar's
built-in patch coverage when the check and repository provide enough evidence to author a safe change.
For example, repair a real CI workflow using the project's declared test command. Leave organization
settings, policy exceptions, license selection and missing ownership decisions to the maintainer. Never
silence a check, dilute tests or invent a contact to raise the score.

Use an isolated review branch, preserve unrelated local work, and group compatible file changes into one
reviewable PR. Deduplicate overlapping edits and order dependent fixes. Run relevant formatting, lint,
build, test and check-specific validation using the project's own tooling. Record failures and skipped
checks honestly. Keep unverified changes out of a ready-for-review PR. If no safe changes remain, return
the assessment without opening an empty PR. Never push directly to the default branch or merge. On rerun,
recognize existing work and avoid duplicate PRs.

Return a concise report mapping each check ID to evidence, changed files, validation result, PR link or
reason for deferral, and the next action. Distinguish local success, awaiting review and provider-verified
compliance. Support a later verification run from the PR link and check IDs without relying on chat
history. After merge, use hangar_verify_fix against the merged revision, refresh the findings and identify
any persistent or newly introduced failures.

Acceptance scenarios must include two compatible content fixes, one beyond Hangar's patch templates, a
provider setting requiring a maintainer, an unknown check, a suppression and an existing PR in the same
repo. Demonstrate one focused PR, no unintended edits, an actionable handoff and no duplicate PR on a
second run. Also test assessment-only mode, a dirty checkout, failed tests, an ambiguous remote and a
merged change that still fails. Prove the workflow works with Hangar write tools disabled."

## Clarifications

### Session 2026-12-16 (unattended; recommended answers auto-accepted)

- Q: Instructions alone cannot enforce "never run commands from findings", "no edits outside the plan",
  "no duplicate PR" or "respect the mode". Where do those rules live?
  → A: In a small **workflow helper** shipped with Hangar's agent-side package (the same
  `pip install 'hangar[mcp]'` that ships `hangar-mcp`), run as `hangar-fix` (or
  `python -m hangar.agent_workflow`). The portable instructions tell the agent to drive the workflow
  through it. Every rule that can be checked mechanically is enforced and unit-tested there; the
  instructions cover only judgement (what to write) and point at the helper's refusals.
- Q: How does the helper talk to Hangar?
  → A: Through the **merged read-only MCP tools, unchanged**: it calls the adapter's own tool dispatcher
  (`hangar.mcp.server.call`) with the adapter's own client and configuration (`HANGAR_MCP_URL`,
  `HANGAR_MCP_TOKEN_FILE`). So it gets the same argument validation, output-schema validation, scope
  enforcement and error codes as an agent's MCP session, and it can call only the four tools that exist.
  It never calls a write tool; none exists (#220).
- Q: How is the PR opened when Hangar has no write tool?
  → A: Through the agent's own Git provider access. The helper pushes the review branch with the
  checkout's own Git credentials (never to the default branch, never forced) and renders the PR title and
  body from Hangar's PR template. The agent opens the PR with its own provider tool (for example
  `gh pr create`) and records the URL with `hangar-fix record-pr`. The helper has no merge command.
- Q: Where do the workflow's files live, given "no Hangar files in the target repo"?
  → A: Outside the checkout. Run state, assessments, the isolated worktree and exported patches live in a
  state directory (`--state-dir`, else `$XDG_STATE_HOME/hangar-fix`, else `~/.local/state/hangar-fix`).
  The instructions install into the client's user-level configuration (`~/.claude/skills/`,
  `~/.codex/prompts/`), never into the repository. The only trace in the checkout is Git's own
  bookkeeping: the review branch, and a linked-worktree record under `.git/worktrees/` while a worktree
  exists (removed by `hangar-fix cleanup`).
- Q: What is "existing work" on a rerun, without chat history?
  → A: Three sources, all re-derived each run. (1) The review branch `hangar-fix/<repo_id>` on the push
  remote: if it exists and is not merged into the default branch, the workflow has an open change and does
  not create another; its commits carry `Hangar-Check:` trailers naming the checks it covers. (2) Hangar's
  own `pending` findings (a Hangar PR is open). (3) PRs the agent finds with its provider tool, passed as
  `--covered CHECK=URL`. A check covered by any of them is "already covered by a PR".
- Q: What happens to changes whose validation fails?
  → A: They stay out of any PR. If any discovered validation command fails, `publish` refuses; the commits
  stay on the local review branch and in an exported patch, and the report says "validation failed" with
  the failing command. If nothing failed but the project declares no test command (validation incomplete),
  the PR may only be opened as a **draft**, and the body says why.
- Q: How does the helper decide what counts as "the project's own tooling"?
  → A: It discovers commands only from the repository's declared manifests — `Makefile` targets and
  `package.json` scripts named `format`/`fmt`, `lint`, `build`, `test`, `check` — and runs them by name.
  It accepts no command string from the agent or from Hangar, so a command in a finding, a suppression
  reason or a description can never reach a shell through it.
- Q: When may the agent fix a check that Hangar only reports or hands to the operator (beyond templates)?
  → A: Only a `report`-kind check with no operator-only kind (`settings_patch`, `deep_link`), and only
  when the agent names repository evidence for the change — paths that must exist in the checkout (for
  CI: the workflow file and the manifest that declares the test command). The helper verifies the paths
  exist. Provider settings and deep-link checks can never be claimed as locally fixable. `license` is
  always the maintainer's (licence selection). `codeowners` and `security_md` need an ownership or contact
  decision, so they default to the maintainer and can be claimed only with named evidence.
- Q: How are "never silence a check, dilute tests or invent a contact" enforced?
  → A: `commit` refuses a change that edits `.hangar.json`, deletes or shrinks a test file, adds
  `continue-on-error`, `|| true`, or a skip/xfail marker, touches any file the plan did not declare for
  the check, or adds an e-mail address or `@handle` that appears nowhere in the base tree or its history
  (unless the operator supplies it with `--contact`).
- Q: How does a later verification run work from a PR link and check ids alone?
  → A: `hangar-fix verify --pr URL --check ID…` fetches the default branch, confirms that the review
  commits are merged (ancestors of the default-branch head), calls `hangar_verify_fix` with
  `expected_revision` set to that head, polls to completion, re-lists every page of findings, and reports
  each requested check as provider-verified, still failing or inconclusive, plus any failure that is new
  since the baseline recorded in the merged commits' `Hangar-Baseline:` trailer. Before the merge it
  refuses ("awaiting review"), so an unmerged PR can never look verified.
- Q: How is stale evidence refreshed?
  → A: After `git fetch`, the helper compares the evaluation's `observed_revision` with the remote
  default-branch head. If they differ, or the snapshot is stale, and the token has `verify`, it asks
  `hangar_verify_fix` for one fresh read (expected revision = the remote head) and re-lists. If the
  evidence is still stale or cannot be refreshed, every failure is classified "blocked by missing
  evidence" and nothing is edited. An evaluation that names no revision (a demo connection) is reported as
  "revision unconfirmed"; the run continues only if the snapshot is fresh.
- Q: How is the end-to-end fixture made hermetic?
  → A: A pytest suite runs a real Hangar (uvicorn on an ephemeral loopback port) with a live-shaped
  connection whose provider is a **fixture provider** that reads a local bare Git repository (the
  "remote"), so `hangar_verify_fix` evaluates the real merged revision. A scripted agent drives the
  `hangar-fix` CLI as a subprocess against a local clone, and a file-backed fixture forge records PRs and
  performs merges into the bare remote. No network, no provider account, no real coding agent.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Assess a checkout honestly, without changing anything (Priority: P1)

A maintainer runs the workflow in assessment-only mode from a connected checkout. The agent identifies
the intended upstream, reads every page of findings from one evaluation, checks the evidence is current,
reads a fix plan for each confirmed failure, and returns a report that classifies every failure and keeps
unknown and suppressed checks visible separately. Nothing is written to the checkout or the remote.

**Why this priority**: The assessment is the base of every other mode and is useful on its own; it must
never mutate anything.

**Independent Test**: Run the fixture's assessment-only scenario; the report lists every check with its
class and next action, and the checkout, branches, remote and forge are unchanged.

**Acceptance Scenarios**:

1. **Given** a repo with two content failures, a CI failure, a branch-protection failure, an unknown
   check, a suppressed check and a check with an open Hangar PR, **When** the maintainer runs assessment
   only, **Then** the report classifies them as locally fixable (3, one beyond templates), requiring a
   maintainer (branch protection, with its deep link), already covered by a PR (with its URL), and lists
   the unknown and suppressed checks in their own sections.
2. **Given** assessment-only mode, **When** the run finishes, **Then** no worktree, branch, commit, push
   or PR exists and the checkout's status is byte-identical.
3. **Given** a suppression reason or description containing a shell command, **When** any mode runs,
   **Then** the command is never executed and the text is shown only as quoted repository data.
4. **Given** findings spanning several pages, **When** the run lists findings, **Then** it reads every
   page of the same evaluation and restarts (bounded) if the evaluation changes mid-read.

---

### User Story 2 - Open one focused PR for the safe fixes (Priority: P1)

In PR mode the agent prepares an isolated review branch, authors the locally fixable changes, validates
them with the project's own tooling, commits them in dependency order, pushes the branch and opens one
PR whose body maps each check to evidence, files and validation.

**Why this priority**: It is the outcome the maintainer asked for.

**Independent Test**: Run the fixture's PR scenario; exactly one PR exists, it touches exactly the
planned files, and its body is the rendered template with the machine-readable block.

**Acceptance Scenarios**:

1. **Given** the US1 repo, **When** the maintainer runs PR mode, **Then** exactly one PR is opened
   containing the two content fixes and the CI repair, and nothing for the covered, maintainer, unknown
   or suppressed checks.
2. **Given** an edit outside the plan, to `.hangar.json`, or one that weakens a test, **When** the agent
   commits, **Then** the helper refuses and names the offending file and rule.
3. **Given** the checkout has uncommitted and untracked local work, **When** the workflow runs, **Then**
   that work is byte-identical afterwards, no stash is created, the current branch is unchanged, and the
   PR contains none of it.
4. **Given** the project's tests fail on the review branch, **When** the agent publishes, **Then** no PR
   is opened, the failing command is recorded, and the change remains as a local patch.
5. **Given** no safe change remains, **When** PR mode runs, **Then** no branch is pushed and no PR is
   opened; the assessment is returned.
6. **Given** the same repo after the PR was opened, **When** the workflow runs again, **Then** it
   recognizes the open review branch, reports those checks as covered by that PR, and opens no second PR.

---

### User Story 3 - Prepare a local patch only (Priority: P2)

In patch mode the agent does everything up to and including validation and commits on the local review
branch, exports a patch to the state directory, and never pushes or opens a PR.

**Independent Test**: Run the fixture's patch scenario; a patch file and local branch exist; the remote
and forge are unchanged; `publish` is refused.

**Acceptance Scenarios**:

1. **Given** patch mode, **When** the agent tries to publish, **Then** the helper refuses with a
   mode error.
2. **Given** assessment mode, **When** the agent tries to prepare or commit, **Then** the helper refuses.

---

### User Story 4 - Resolve the intended upstream safely (Priority: P2)

Before editing, the workflow identifies which remote and which Hangar connection the checkout belongs to,
and stops when that is ambiguous.

**Acceptance Scenarios**:

1. **Given** a remote that matches repositories on two Hangar connections, **When** the workflow starts,
   **Then** it stops before editing and lists the candidates; rerunning with `--connection` proceeds.
2. **Given** two remotes that resolve to different Hangar repositories, **When** the workflow starts,
   **Then** it stops and asks for `--remote`.
3. **Given** `origin` is a fork not in Hangar's inventory and `upstream` resolves, **When** the workflow
   starts, **Then** it reports the fork and requires an explicit `--remote`/`--push-remote` choice.

---

### User Story 5 - Verify after merge from the PR link and check ids (Priority: P2)

After the PR merges, a later run (no chat history) verifies the requested checks against the merged
revision, refreshes findings and reports persistent and newly introduced failures.

**Acceptance Scenarios**:

1. **Given** the PR merged and the fixes are on the default branch, **When** `verify --pr URL --check …`
   runs, **Then** each check is reported provider-verified from Hangar's fresh read at the merged revision.
2. **Given** the PR is not merged yet, **When** verify runs, **Then** it refuses and reports "awaiting
   review" without asking Hangar for a read.
3. **Given** the merged change still fails in the provider's read and another commit broke a check that
   passed before, **When** verify runs, **Then** the report names the persistent failure and the newly
   introduced one, and nothing is called verified that Hangar did not verify.

---

### User Story 6 - Portable instructions and examples for both clients (Priority: P3)

A maintainer installs the instructions for Claude Code or Codex into their user-level configuration and
invokes the workflow in each mode with a documented one-liner.

**Acceptance Scenarios**:

1. **Given** `hangar-fix instructions --client claude-code --install`, **Then** a skill is written under
   the user's Claude Code skills directory and nowhere in the checkout; likewise for Codex prompts.
2. **Given** the docs, **Then** they show invocations for both clients in all three modes and the MCP
   configuration for both.

### Edge Cases

- The token lacks `verify`: stale evidence cannot be refreshed, so failures are blocked; post-merge
  verify reports that verification is unavailable (never a pass).
- Hangar's verify cooldown (429) or an in-flight read (409): the helper reports `retry_after_seconds`
  and stops; it never loops.
- The remote default branch moved after the assessment: `prepare` re-checks the head and refuses to build
  on evidence for a different revision.
- The checkout is in a detached HEAD or has no remote: the workflow stops with a clear reason.
- A check claimed beyond templates without evidence paths, or with paths that do not exist: refused.
- Two checks declare the same file: they are committed together once (deduplicated), never twice.
- A dependency cycle among declared fixes: refused.
- The review branch exists but is already merged: it is not "existing work"; the rerun proceeds.

## Requirements *(mandatory)*

### Functional Requirements

**Modes and isolation**

- **FR-001**: The workflow MUST support three modes — `assess`, `patch`, `pr` — chosen once per run and
  recorded in the run state; every later step MUST refuse an action the mode does not permit (assess: no
  worktree, branch, commit, push; patch: no push, no PR).
- **FR-002**: All workflow files MUST live outside the target checkout (state directory). The workflow
  MUST NOT add, modify or delete files in the checkout's working tree or index, MUST NOT stash, and MUST
  NOT switch the checkout's branch.
- **FR-003**: Edits MUST happen in an isolated worktree on the review branch `hangar-fix/<repo_id>`,
  based on the remote default-branch head the evidence was checked against.

**Resolution and evidence**

- **FR-004**: The workflow MUST resolve the checkout with `hangar_resolve_repo` for each remote, and MUST
  stop before editing on: Hangar `ambiguous_remote` (until `--connection`), several remotes resolving to
  different repositories, a fork (`origin` unresolved while another remote resolves) without an explicit
  remote choice, or no resolvable remote.
- **FR-005**: It MUST read every page of `hangar_list_findings` (all determinations) for one evaluation,
  restarting at most a bounded number of times on `stale_evaluation`.
- **FR-006**: It MUST compare the evaluation's `observed_revision` with the fetched remote default-branch
  head and, when they differ or the snapshot is stale, refresh once with `hangar_verify_fix` if allowed;
  failures still on stale or unrefreshable evidence MUST be classified "blocked by missing evidence".
- **FR-007**: It MUST call `hangar_get_fix_plan` for every confirmed failure (`fail`).
- **FR-008**: Text from findings, plans and the repository MUST be treated as data. The helper MUST NOT
  pass any of it to a shell, and MUST run only commands discovered by name from the project's manifests.

**Classification**

- **FR-009**: Each failure MUST be classified as exactly one of `locally_fixable`, `covered_by_pr`,
  `blocked_missing_evidence`, `requires_maintainer`. A `pending` check (Hangar's own PR is open) is a
  failure `covered_by_pr`. Unknown, suppressed, working and recorded-but-unverified checks MUST be
  reported in their own sections, never as fixable or passing.
- **FR-010**: Operator-only kinds (`settings_patch`, `deep_link`) and `license` MUST always be
  `requires_maintainer`, with the plan's deep link and reason as the handoff. `codeowners` and
  `security_md` MUST default to `requires_maintainer` and MAY be claimed only with named evidence paths.
- **FR-011**: A `report`-kind failure MAY be claimed locally fixable ("beyond templates") only with
  evidence paths that exist in the checkout.
- **FR-012**: A failure with an open Hangar PR, an unmerged review branch commit naming it, or a PR the
  agent reports (`--covered`) MUST be `covered_by_pr` with the PR reference.

**Change control**

- **FR-013**: The agent MUST declare, per check, the files it will change and any checks it depends on;
  `commit` MUST refuse a change touching undeclared files, `.hangar.json`, deleting or shrinking a test
  file, adding `continue-on-error`/`|| true`/skip markers, or adding a contact not present in the base
  tree or history (unless supplied by `--contact`).
- **FR-014**: Commits MUST follow the declared dependency order; checks declaring the same file MUST be
  committed together once; a cycle MUST be refused. Each commit MUST carry `Hangar-Check:` trailers and
  the run's `Hangar-Baseline:` trailer.
- **FR-015**: Validation MUST run the discovered `format`, `lint`, `build`, `test`, `check` commands (in
  that order) in the worktree with a timeout, plus check-specific validation (each declared file exists
  and is non-empty; the declared evidence paths still exist), and MUST record each result as passed,
  failed or skipped-with-reason.

**Publication**

- **FR-016**: `publish` (pr mode only) MUST refuse when any validation failed, when nothing is committed,
  when the review branch already exists unmerged on the remote, or when the push target is the default
  branch; it MUST push without force and MUST mark the PR draft when validation is incomplete.
- **FR-017**: The PR title and body MUST be rendered from Hangar's PR template and include, per check,
  evidence, files, validation, and a machine-readable block naming the connection, repository, check ids,
  baseline failures and base revision.
- **FR-018**: The workflow MUST NOT merge, MUST NOT push to the default branch, and MUST NOT call any
  Hangar write tool; it MUST work with only `findings:read` (plus optional `verify`).

**Reporting and verification**

- **FR-019**: Every run MUST produce a report (Markdown and JSON) mapping each check id to evidence,
  changed files, validation result, PR link or deferral reason, and next action, with a status from
  `local_success`, `awaiting_review`, `provider_verified`, `still_failing`, `inconclusive`, `deferred`.
- **FR-020**: `verify` MUST refuse before the review commits are merged, MUST call `hangar_verify_fix` with
  the merged head as `expected_revision`, MUST report only Hangar's `verified_pass` as provider-verified,
  and MUST name persistent and newly introduced failures after re-listing findings.
- **FR-021**: The instructions MUST be single-sourced and installable for Claude Code and Codex into the
  user's configuration; docs MUST show invocations for both clients in all three modes.

### Key Entities

- **Run**: mode, resolved repository (connection, repo, remote, push remote, default branch), evaluation
  id, observed and remote revisions, findings, plans, classification, declared fix plan, validation
  results, commits, PR reference. Stored as JSON in the state directory.
- **Finding classification**: check id, class or visible section, reason, evidence, handoff, next action.
- **Fix declaration**: check id, files, depends_on, beyond_template evidence paths, summary.
- **Validation result**: command name, source manifest, outcome, exit code, duration, output tail.
- **Report**: per-check rows plus run-level summary; the PR body's machine-readable block is its subset.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: In the fixture's mixed repo, PR mode opens exactly 1 PR touching exactly the 3 planned
  fixes' files; a second run opens 0 PRs.
- **SC-002**: Assessment-only mode leaves 0 changes (checkout status, branches, remote refs, forge).
- **SC-003**: Every rule listed in FR-001, FR-002, FR-004, FR-008, FR-013, FR-016, FR-018 and FR-020 has
  at least one automated test that fails if the rule is removed.
- **SC-004**: The end-to-end suite runs in CI with no network and no provider account, in under 2 minutes.
- **SC-005**: Post-merge verification reports provider-verified only for checks Hangar returned as
  `verified_pass` at the merged revision, and names every persistent and newly introduced failure.

## Assumptions

- The agent has its own Git credentials for the push remote and its own provider tool for opening PRs.
- Hangar's agent channel is enabled and the token covers the repository (spec 008).
- Real-repository acceptance with a real coding agent (Claude Code or Codex) and a real provider is owner
  verification, tracked in a follow-up issue that links #221 (the 06a demo).
- `hangar_open_fix_pr` (#220) is out of scope; nothing here depends on it.
- Remediation code (spec 009's lane) and the MCP tools are not changed.
