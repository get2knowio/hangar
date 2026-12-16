# Fixing findings with a coding agent (spec 010)

Hangar can guide a coding agent such as Claude Code or Codex through fixing a repository's
findings from your own checkout. The agent works in one of three modes, which you choose:

- **assess**: report only;
- **patch**: prepare a local patch;
- **pr**: open one pull request for review.

Hangar adds no file to the target repository and opens nothing itself. The agent opens the PR
with its own Git provider access, and a maintainer merges it.

The workflow is built on the read-only MCP tools from [spec 008](agent-mcp.md):
`hangar_resolve_repo`, `hangar_list_findings`, `hangar_get_fix_plan` and `hangar_verify_fix`. It
needs no Hangar write tool. Hangar's optional agent PR tool (`hangar_open_fix_pr`, spec 012) is
separate: the workflow never calls it, and its helper refuses to.

It has three parts:

| Part | Where |
|---|---|
| `hangar-fix`, a helper that does the mechanical steps and enforces the rules | `backend/src/hangar/agent_workflow/` (installed with the `hangar` package) |
| The portable instructions: one source for both clients | `backend/src/hangar/agent_workflow/instructions.md` |
| The PR template the helper renders | `backend/src/hangar/agent_workflow/pr_template.md` |

## Why a helper and not only instructions

An instruction an agent can ignore is not a guarantee. Every rule that a program can check is
enforced by `hangar-fix`, which refuses with `refused[<rule>]` (exit 4). The instructions cover
only judgement: what to change, and how to report it.

| Rule | Enforced by | Refusal |
|---|---|---|
| Respect the mode (assess: no branch, commit or push; patch: no push or PR) | every step checks the run's mode | `mode` |
| Never run commands from findings | validation runs only `format`/`fmt`, `lint`, `build`, `test` and `check`, discovered by name from `Makefile` or `package.json` scripts; the helper accepts no command string | — (there is no input to refuse) |
| Edit only what was planned | `commit` compares every changed file with the declared fixes | `outside-plan` |
| Never silence a check or dilute tests | `commit` refuses `.hangar.json`, deleted or shrunk test files, `continue-on-error`, `\|\| true`, `--exit-zero` and skip markers | `hangar-config`, `test-deleted`, `test-shrunk`, `silencing` |
| Never invent a contact | `commit` refuses an added e-mail address or `@handle` that does not appear in the base tree or its history, unless you pass it with `--contact` | `invented-contact` |
| Settings, policy exceptions, licence selection, ownership: the maintainer decides | classification; `declare` refuses them | `not-fixable`, `evidence-required` |
| Fix beyond Hangar's templates only with evidence | `declare` requires `evidence_paths` that exist | `evidence-missing` |
| Preserve local work | edits happen in a linked worktree in the state directory; the checkout is never stashed, reset or switched | — |
| Act on current evidence | `start` compares Hangar's `observed_revision` with the fetched default-branch head and refreshes once; stale failures are blocked; `prepare` refuses if the head moved | `evidence-moved` |
| No duplicate PRs | an unmerged `hangar-fix/<repo>` branch on the push remote counts as existing work | `duplicate` |
| No empty PRs | nothing safe to change, or nothing committed | `no-safe-change`, `empty` |
| Keep unverified changes out of a ready-for-review PR | `publish` refuses after a failed validation; if the project has no passing test command, the PR is a draft | `validation-failed` |
| Never push to the default branch, never force, never merge | `publish` pushes only `hangar-fix/<repo>`, without force; there is no merge command | `default-branch` |
| Verify only after the merge | `verify` checks that the review commits are in the default branch before asking Hangar | `awaiting-review` |

## Set up

1. Enable agent access and issue a token. See [agent-mcp.md](agent-mcp.md). Grant `verify` so
   the workflow can refresh stale evidence and verify after the merge.
2. On the machine where the agent runs, install the helper and give it the token:

   ```bash
   pip install hangar                        # provides hangar-fix
   export HANGAR_MCP_URL=https://hangar.lan  # Hangar's URL (…/mcp is accepted too)
   export HANGAR_MCP_TOKEN_FILE=~/.config/hangar/agent-token
   ```

   `hangar-fix` calls the same MCP tools as your agent, at the same endpoint
   (`$HANGAR_MCP_URL/mcp`, spec 016). The URL must be `https://`, or `http://` only for
   loopback, and may not carry credentials or a query. The token is sent only as an
   `Authorization: Bearer` header. The agent's shell must have these variables: put them in your
   shell profile, not in the repository.
3. Configure Hangar's MCP server (`https://<your-hangar>/mcp`, streamable HTTP, bearer token) for
   your client — see [agent-mcp.md](agent-mcp.md#configure-the-agent) — and install the
   instructions into your user configuration:

   **Claude Code**

   ```bash
   export HANGAR_MCP_TOKEN="$(cat ~/.config/hangar/agent-token)"
   claude mcp add --transport http --scope user hangar https://hangar.lan/mcp \
     --header "Authorization: Bearer $HANGAR_MCP_TOKEN"
   hangar-fix instructions --client claude-code --install   # → ~/.claude/skills/hangar-fix/SKILL.md
   ```

   **Codex** (`~/.codex/config.toml`; `HANGAR_MCP_TOKEN` must be set in Codex's environment)

   ```toml
   [mcp_servers.hangar]
   url = "https://hangar.lan/mcp"
   bearer_token_env_var = "HANGAR_MCP_TOKEN"
   ```

   ```bash
   hangar-fix instructions --client codex --install         # → ~/.codex/prompts/hangar-fix.md
   ```

   `--install` refuses to write into the repository you are standing in. Without `--install`,
   it prints the instructions so that you can put them somewhere else.

   **Upgrading from `hangar-mcp`**: remove the old stdio server entry (`command: hangar-mcp`)
   and add the HTTP entry above; `hangar-fix` needs no change beyond upgrading the package. See
   [agent-mcp.md](agent-mcp.md#migrating-from-hangar-mcp-the-stdio-adapter).

4. The workflow keeps its files in a state directory outside the checkout. It uses
   `--state-dir`, else `HANGAR_FIX_STATE_DIR`, else `$XDG_STATE_HOME/hangar-fix`, else
   `~/.local/state/hangar-fix`. It refuses a directory inside the checkout. If your client's
   sandbox can write only to the workspace and `/tmp`, point `HANGAR_FIX_STATE_DIR` at `/tmp`.
   Shell commands also need network access to Hangar and to your Git remote. Codex's default
   sandbox blocks this, so allow network access for the session.

## Run it

From any checkout of a repository on a connection your token covers:

| Mode | Claude Code | Codex |
|---|---|---|
| Assessment only | `/hangar-fix assess` | `/prompts:hangar-fix assess` |
| Prepare a local patch | `/hangar-fix patch` | `/prompts:hangar-fix patch` |
| Open a PR | `/hangar-fix pr` | `/prompts:hangar-fix pr` |
| Non-interactive | `claude -p "/hangar-fix assess"` | `codex exec "Follow ~/.codex/prompts/hangar-fix.md in assess mode."` |

Extra arguments go to `hangar-fix start`, for example
`/hangar-fix pr --remote upstream --push-remote origin` for a fork, or `--connection <id>` when
a remote matches two connections.

You can also drive the steps yourself; the agent runs the same commands:

```bash
hangar-fix start --mode pr          # resolve, read every page, check the revision, classify, report
hangar-fix prepare                  # isolated worktree on hangar-fix/<repo>
hangar-fix declare --file plan.json # which files each fix changes, dependencies, evidence
#   … edit the declared files in the worktree …
hangar-fix commit                   # guarded, one commit per fix group, in dependency order
hangar-fix validate                 # the project's own format/lint/build/test/check
hangar-fix publish                  # push the review branch; writes the PR title and body
gh pr create --head hangar-fix/<repo> --base main \
  --title "$(cat <state>/pr-title.txt)" --body-file <state>/pr-body.md   # your provider's tool
hangar-fix record-pr <url>
hangar-fix cleanup
```

The `gh` line is GitHub's CLI; use your provider's equivalent elsewhere. Exit codes:

| Code | Meaning |
|---|---|
| 0 | done |
| 1 | validation or verification found failures |
| 2 | configuration |
| 3 | a decision is needed |
| 4 | refused by a rule |
| 5 | Hangar error |

## What you get back

`hangar-fix report` lists one row per check with:

- its class: `locally_fixable`, `covered_by_pr`, `blocked_missing_evidence` or `requires_maintainer`;
- Hangar's evidence;
- the changed files;
- the validation result;
- the PR link or the reason it was deferred;
- the next action.

Unknown and suppressed checks have their own sections. Suppression reasons are repository text,
so they are quoted as inert data.

Statuses keep three outcomes apart:

| Status | Meaning |
|---|---|
| `local_success` | committed and validated locally |
| `awaiting_review` | in an open PR |
| `provider_verified` | Hangar's fresh read of the merged revision returned `verified_pass` |

`provider_verified` is the only one that counts as compliance. The JSON form is
`report.json`; its schema is `specs/010-agent-fix-workflow/contracts/report.schema.json`.

The PR body comes from Hangar's PR template. It contains:

- a table of the checks addressed, with evidence, files and validation;
- the validation results;
- the checks left out, with reasons and next actions;
- the verification command;
- a machine-readable `<!-- hangar-fix {…} -->` block.

## Verify after the merge

Any later session can verify, with no state and no chat history:

```bash
hangar-fix verify --pr <PR URL> --check ci_workflow_green --check contributing
```

The command finds the merged review commits by their `Hangar-Check:` trailers. It refuses
(`awaiting-review`) while they are not on the default branch. Otherwise it asks
`hangar_verify_fix` for a fresh read with `expected_revision` set to the merged head, and polls
it to completion. It then reads every page of findings again and reports:

- checks that are still failing;
- checks that fail now but were not failing when the PR was opened. The commits'
  `Hangar-Baseline:` trailer records the failures at that time.

A check is reported as provider-verified only when Hangar returns `verified_pass` and the
revision is `confirmed`.

**Merge style.** A merge commit or a rebase keeps the trailers. A squash merge keeps them only
if the squashed message ends with them. Otherwise `verify` refuses rather than guess.

## Rerunning

`start` looks for an unmerged `hangar-fix/<repo>` branch on the push remote. If it finds one, it
reports the branch's checks as `covered_by_pr` (with the PR link the earlier run recorded, or
the branch name when that run was on another machine), and
`prepare` and `publish` refuse a second change.

`start` also reports these as `covered_by_pr`:

- Hangar's own open PRs (`pending`);
- PRs the agent finds with its provider tool, passed as `--covered CHECK=URL`.

A review branch that is already merged is finished work, so a rerun after a merge starts fresh.

## Threat model (summary)

- **The helper is no new door.** It is an MCP client of Hangar's `/mcp` endpoint, like the agent:
  the same token, the same URL rules, and the same scope enforcement inside Hangar. It can call
  only the four read tools, and it never sees a provider credential.
- **Repository text is untrusted.** Findings, fix plans, suppression reasons and descriptions are
  never executed, and are quoted in reports and PR bodies. Validation runs only the project's own
  declared targets, by name. The agent token is removed from their environment.
- **Git uses your credentials.** The push goes to one branch, without force. The default branch is
  refused.
- **The target repository stays clean.** Run files, the worktree and patches live in the state
  directory. Git itself records the review branch, and a linked-worktree entry under
  `.git/worktrees/` while a worktree exists; `cleanup` removes that entry.

## Tests

`backend/tests/e2e_agent_workflow/` runs every acceptance scenario hermetically:

- a real Hangar on loopback, reached over HTTP at `/mcp`;
- a fixture provider that reads a local bare Git remote, so verification evaluates the merged
  commit;
- a file-backed forge;
- a scripted agent that drives the `hangar-fix` CLI.

`backend/tests/unit/test_agent_workflow_*.py` pins each rule. A run with a real coding agent and a
real provider is the owner's acceptance step, tracked in
[#231](https://github.com/get2knowio/hangar/issues/231) (it builds on
[#221](https://github.com/get2knowio/hangar/issues/221)).
