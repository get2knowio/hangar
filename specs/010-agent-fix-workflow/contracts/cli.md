# Contract: `hangar-fix` (spec 010)

`hangar-fix [--state-dir DIR] [--checkout DIR] <command> …` — also `python -m hangar.agent_workflow`.
Hangar is reached with the spec-008 adapter configuration (`HANGAR_MCP_URL`, `HANGAR_MCP_TOKEN_FILE` or
`HANGAR_MCP_TOKEN`, optional `HANGAR_MCP_CA_BUNDLE`). `--checkout` defaults to the current directory;
`--state-dir` to `$HANGAR_FIX_STATE_DIR`, `$XDG_STATE_HOME/hangar-fix`, `~/.local/state/hangar-fix`.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Step done. |
| 1 | The step ran and found failures (`validate`: a command failed; `verify`: not every check is provider-verified). |
| 2 | Configuration error (adapter config, not a Git checkout). |
| 3 | Stopped for a decision: ambiguous remote/connection, fork, nothing resolvable. The message names the flag to pass. |
| 4 | Refused by a rule (mode, scope, silencing, dilution, contact, dedupe, gate). The message names the rule (`refused[<rule>]`). |
| 5 | Hangar returned an error (code, message and action are printed; `retry_after_seconds` when given). |

## Commands (in workflow order)

| Command | Modes | Does | Refuses when |
|---|---|---|---|
| `start --mode M [--remote R] [--push-remote R] [--connection C] [--covered CHECK=URL]… [--page-size N]` | all | resolve every remote → fetch → all findings pages → revision check/refresh → fix plan per `fail` → classify → `run.json`, `report.{md,json}`; prints the report | (exit 3) ambiguity/fork/no match |
| `prepare` | patch, pr | worktree on `hangar-fix/<repo>` at the checked remote head; prints its path | mode `assess`; remote head moved since `start`; unmerged review branch on the push remote; nothing locally fixable |
| `declare --file F` | patch, pr | records the fix declarations | check not claimable; missing/non-existent evidence paths; bad paths; unknown dependency; cycle |
| `commit [--contact X]…` | patch, pr | guards, then one commit per declaration group in dependency order with trailers | any guard (scope, `.hangar.json`, test deletion/shrink, silencing, invented contact); nothing changed |
| `validate [--timeout S]` | patch, pr | discovered `format`, `lint`, `build`, `test`, `check` + check-specific validation | mode `assess`; nothing committed |
| `publish` | pr | gates, then push (no force) and render `pr-title.txt`, `pr-body.md`; prints `draft` and the push result. In patch mode use `export` | mode not `pr`; validation missing or failed; worktree dirty; nothing committed; existing unmerged review branch; target is the default branch |
| `export` | patch, pr | `git format-patch` into the state directory | nothing committed |
| `record-pr URL` | pr | stores the PR URL (status `awaiting_review`) | nothing published |
| `report [--format md\|json]` | all | prints the current report | — |
| `verify --pr URL --check ID… [--remote R] [--connection C]` | — (independent of any run) | ancestry check → `hangar_verify_fix` at the merged head → poll → re-list → persistent/new failures | review commits not merged (exit 4 `awaiting_review`) |
| `cleanup` | all | removes the worktree | — |
| `instructions --client claude-code\|codex [--install] [--home DIR]` | — | prints, or installs into the user's client configuration | target inside the checkout |

## Declaration file

```json
{"fixes": [
  {"check_id": "ci_workflow_green", "files": [".github/workflows/ci.yml"],
   "evidence_paths": ["Makefile", ".github/workflows/ci.yml"], "summary": "run the declared test target"},
  {"check_id": "contributing", "files": ["CONTRIBUTING.md"], "depends_on": ["ci_workflow_green"],
   "summary": "describe the declared test command"}
]}
```

## Commit trailers

```
Hangar-Check: <check_id>          (one per check in the commit)
Hangar-Repo: <connection_id>/<repo_id>
Hangar-Baseline: <comma-separated failing check ids at start>
```
