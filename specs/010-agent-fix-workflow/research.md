# Research: Agent fix workflow (spec 010)

Each decision: what was chosen, why, and what was rejected.

## D1 — Mechanical rules live in a helper CLI, not only in prose

**Decision**: `hangar-fix` (`hangar.agent_workflow`) performs and enforces every rule that can be checked
by a program. The instructions handle judgement and tell the agent to drive the workflow through it.
**Why**: An instruction an agent can ignore is not a guarantee. A refusal from a tested function is.
**Rejected**: instructions-only (unenforceable, untestable); a Hangar server-side workflow (would make
Hangar touch the agent's checkout and need write credentials — the opposite of spec 008's design).

## D2 — The helper calls the merged MCP tools in-process, unchanged

**Decision**: `hangar.agent_workflow.hangar` calls `hangar.mcp.server.call(client, name, args)` with a
`HangarAgentClient` built from `hangar.mcp.client.load_config()`.
**Why**: Same argument validation, output-schema validation, error shapes and token handling as an MCP
session; no second client; the helper can only reach the four tools that exist (proof of "write tools
disabled"). **Rejected**: spawning `hangar-mcp` over stdio from the helper (a second process and protocol
for no extra guarantee); raw HTTP (would duplicate the adapter and bypass its output validation).

## D3 — Isolation with a linked Git worktree in the state directory

**Decision**: `git worktree add -b hangar-fix/<repo_id> <state>/worktree <remote>/<default>`. The user's
working tree, index, stash and current branch are never touched. `cleanup` removes the worktree (and its
`.git/worktrees/` record).
**Why**: Preserves unrelated local work by construction. **Rejected**: stash/checkout in place (touches the
user's work); a separate clone (loses the checkout's remote/credential config).

## D4 — Deterministic review branch, re-derived "existing work"

**Decision**: one review branch per repository, `hangar-fix/<repo_id>`. A rerun lists the push remote's
heads (`git ls-remote`); an unmerged review branch is existing work, and its commits' `Hangar-Check:`
trailers name the checks it covers. **Why**: provider-neutral, needs no chat history and no forge API.
**Rejected**: per-run branch names (duplicates on rerun by design).

## D5 — PRs are opened by the agent's own provider tool

**Decision**: the helper pushes (no force, never the default branch) and renders title/body; the agent
runs its provider CLI and records the URL (`record-pr`). **Why**: #220 does not exist; the prompt requires
the agent's own access; keeps platform specifics out of Hangar code.

## D6 — Classification table

| Hangar state | Class / section |
|---|---|
| `pending` (Hangar's PR is open), or `fail` with an open Hangar PR, an unmerged review commit, or `--covered` | covered_by_pr |
| `fail` on stale/unrefreshable evidence | blocked_missing_evidence |
| `fail`, kind `settings_patch`/`deep_link`, or check `license` | requires_maintainer (never overridable) |
| `fail`, check `codeowners`/`security_md` | requires_maintainer unless claimed with evidence |
| `fail`, kind `report` | requires_maintainer unless claimed beyond-template with evidence |
| `fail`, kind `config_pr` | locally_fixable (the agent may defer it to the maintainer with a reason) |
| `unknown` / `suppressed` / `working` / `remediated` | own sections, never fixable |

## D7 — Validation discovers commands by name from manifests

**Decision**: targets in `Makefile`/`makefile`/`GNUmakefile` and scripts in `package.json` named
`format|fmt`, `lint`, `build`, `test`, `check`; run as `make <target>` / `npm run <script>` with an
argument list (no shell), a timeout (default 600 s) and a clean environment that keeps `PATH`/`HOME`.
**Why**: "the project's own tooling" and no channel from finding text to a shell. **Rejected**: letting
the agent pass commands (the injection channel the prompt forbids).

## D8 — Publication gates

Failed validation → refuse publish (change stays local). No failure but a missing `test` command →
draft only. Nothing committed → refuse ("no empty PR"). Existing unmerged review branch → refuse
(duplicate). Push target = default branch → refuse.

## D9 — Change-control guards

Refuse: undeclared files; `.hangar.json`; deleted test files or test files with fewer lines; added
`continue-on-error: true`, `|| true`, `@pytest.mark.skip`, `xfail`, `.skip(`, `it.skip`, `test.skip`;
added e-mail addresses or `@handles` absent from the base tree and history unless `--contact`. Test files:
paths with a `test`/`tests`/`__tests__`/`spec` segment or `test_*`/`*_test.*`/`*.test.*`/`*.spec.*` names.

## D10 — Report and PR body

JSON (`report.json`, schema in contracts) plus Markdown. The PR body embeds the JSON subset in an HTML
comment `<!-- hangar-fix {...} -->` and the commits carry trailers, so verification needs only the PR
link, the check ids and the Git history.

## D11 — Verification

Refuse unless every review commit is an ancestor of the fetched default head (unmerged → awaiting
review, no Hangar call). Call `hangar_verify_fix(check_ids, expected_revision=head)`, poll with the
returned `verification_id` (bounded: 30 polls, honouring `retry_after_seconds`, capped at 5 s each),
re-list all pages, diff against the `Hangar-Baseline:` trailer for new failures.

## D12 — Hermetic end-to-end fixture

uvicorn on an ephemeral loopback port (as `test_mcp_stdio.py`), a live-shaped connection whose provider is
replaced (`registry.provider_for`) by a fixture provider that reads the bare remote's default head with
`git` and evaluates a handful of checks from files (and runs the repo's `make test` for CI), reporting the
head SHA as `observed_revision`. A JSON fixture forge stores PRs and merges with `git merge --no-ff` in a
scratch clone pushed to the bare remote. A scripted agent stands in for the coding agent. The verify
cooldown is shortened in-process for the suite.
