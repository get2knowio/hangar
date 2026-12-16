# Implementation Plan: Agent fix workflow

**Branch**: `010-agent-fix-workflow` | **Date**: 2026-12-16 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/010-agent-fix-workflow/spec.md`

## Summary

Ship an operator-invoked fix workflow for coding agents as three things, all inside Hangar:

1. **`hangar-fix`**, a small agent-side CLI in the `hangar` package (`hangar.agent_workflow`, installed
   with `hangar[mcp]`). It does every mechanical step and enforces every mechanical rule: mode, isolation,
   remote resolution, full pagination, revision comparison and refresh, classification, change control
   (plan scope, no silencing, no invented contacts), dependency-ordered commits, discovered-only
   validation, publication gates, duplicate detection, reports, and post-merge verification. It talks to
   Hangar only through the **merged MCP tools, unchanged**, by calling the adapter's own dispatcher
   (`hangar.mcp.server.call`) with the adapter's own client and configuration.
2. **Portable instructions**, single-sourced as package data (`instructions.md`), printed or installed by
   `hangar-fix instructions --client claude-code|codex [--install]` into the client's user-level
   configuration, plus a PR template (`pr_template.md`) the helper renders.
3. **A hermetic end-to-end fixture** (`backend/tests/e2e_agent_workflow/`): a real Hangar on a loopback
   port, a fixture provider that reads a local bare Git remote (so verification evaluates real merged
   revisions), a file-backed fixture forge, and a scripted agent that drives the CLI as a subprocess
   through every acceptance scenario.

Docs: `docs/agent-workflow.md` (setup, example invocations for both clients in all three modes, the
rule table, the threat model); a pointer from `docs/agent-mcp.md`.

## Technical Context

**Language/Version**: Python 3.12+ (agent side; the package's floor), Git ≥ 2.30 on the agent machine.

**Primary Dependencies**: none new. The helper uses the stdlib (`argparse`, `subprocess`, `json`,
`string.Template`), pydantic (already a dependency) and the existing `hangar.mcp` adapter (the `mcp`
extra). No YAML parser: CI workflow checks are textual.

**Storage**: JSON files in a state directory outside the checkout. No database change, no migration.

**Testing**: pytest (serial). Unit tests for each mechanical rule (`tests/unit/test_agent_workflow_*.py`);
the hermetic end-to-end suite under `tests/e2e_agent_workflow/` (collected by the default `pytest` run, so
it runs in CI's Backend job).

**Target Platform**: The agent's machine (Linux/macOS). Hangar's server image is unchanged.

**Project Type**: CLI entry point in the existing backend package plus docs.

**Constraints**: No change to remediation code (spec 009's lane), to the MCP tools, the agent API, the
OpenAPI contract or the frontend. No Hangar write tool. No Hangar files in the target checkout.

**Scale/Scope**: ~9 subcommands, ~1.5k lines of helper code, ~10 end-to-end scenarios.

## Constitution Check

| Principle | How this plan complies |
|---|---|
| I. Provider-agnostic core | Nothing in `domain`/`services`/`providers` changes. The helper is agent-side and provider-neutral: it uses Git (remotes, `ls-remote`, push) and Hangar's tools; PRs are opened by the agent's own provider tool, so the helper contains no platform host or URL format. Every Hangar call carries `(connection_id, repo_id)` from `hangar_resolve_repo`; ambiguity across connections stops the run. |
| II. Human-triggered, PR-first | The workflow is operator-invoked; every content change is a PR from a review branch; the helper refuses to push to the default branch, never forces, and has no merge command. Hangar's own remediation path is untouched. |
| III. Fail closed (NON-NEGOTIABLE) | No new access surface: the helper uses the spec-008 adapter configuration and token (same HTTPS/loopback rule, same token-file handling) and calls only the existing read tools through the same door. It never handles provider credentials; Git uses the checkout's own credentials. Untrusted text is never executed (commands come only from manifests, by name). No new env var weakens a gate; the one new env var (`HANGAR_FIX_STATE_DIR`) only picks a directory and is documented. |
| IV. Checks are data | The helper reads check kinds and determinations from Hangar; its only check-specific knowledge is the maintainer-decision set (`license`, `codeowners`, `security_md`), which is workflow policy from the prompt, not a check definition. |
| V. Simplicity | No new service, dependency or table. One CLI module reusing the adapter. |
| VI. Resilience / rate limits | One refresh read at most per run, one verify per verify run; 429/409 from Hangar are reported with `retry_after_seconds` and stop the step (no loop). Pagination restarts are bounded (3). |
| VII. Typed contracts & tests | Tool outputs are validated against the agent contract models by the adapter's `call`; the helper's own records are pydantic models; every mechanical rule has a unit test; the e2e suite covers each acceptance scenario. |
| VIII. Honest state (NON-NEGOTIABLE) | Local validation is reported as local; only Hangar's `verified_pass` at the confirmed merged revision is "provider-verified"; unknown, suppressed and pending stay visible; skipped validation is recorded as skipped and forces a draft; failed validation blocks the PR; verify before merge refuses rather than calling a check verified. |

Gate result: PASS (no violations; Complexity Tracking empty).

## Project Structure

### Documentation (this feature)

```text
specs/010-agent-fix-workflow/
├── spec.md, plan.md, research.md, data-model.md, quickstart.md, tasks.md
├── contracts/cli.md          # hangar-fix subcommands, exit codes, refusals
├── contracts/report.schema.json
└── checklists/requirements.md
```

### Source Code (repository root)

```text
backend/src/hangar/agent_workflow/
├── __init__.py
├── __main__.py          # python -m hangar.agent_workflow
├── cli.py               # argparse subcommands → steps
├── models.py            # Run, Classification, FixDeclaration, ValidationResult, ReportRow
├── git.py               # thin, argument-list-only git wrapper (no shell)
├── hangar.py            # calls the merged MCP tools via hangar.mcp.server.call
├── resolve.py           # remotes → resolve; fork/ambiguity rules
├── evidence.py          # all-pages listing, revision comparison, refresh
├── classify.py          # classification rules
├── guards.py            # plan scope, silencing, test dilution, contacts, ordering
├── validate.py          # manifest command discovery + run
├── publish.py           # commit, push gates, PR body rendering, dedupe
├── verify.py            # post-merge verification
├── report.py            # Markdown + JSON report
├── state.py             # state directory layout
├── instructions.md      # the portable workflow instructions (single source)
└── pr_template.md       # PR body template
backend/tests/unit/test_agent_workflow_*.py
backend/tests/e2e_agent_workflow/{__init__.py,fixture.py,test_*.py}
docs/agent-workflow.md
```

**Structure Decision**: The helper lives in the backend package because it must import the merged
adapter (`hangar.mcp`) and the agent contract, and ships through the same `hangar[mcp]` install the
agent already uses. `pyproject.toml` gains one console script (`hangar-fix`).

## Phase 0/1 outputs

- [research.md](research.md): decisions D1–D12.
- [data-model.md](data-model.md): run state, classification, declaration, report.
- [contracts/cli.md](contracts/cli.md), [contracts/report.schema.json](contracts/report.schema.json).
- [quickstart.md](quickstart.md): run the e2e suite; try the workflow against the fixture.

## Lane and cross-spec touches

- Spec 009 owns remediation; nothing in `domain/remediation.py`, `services/remediation*`, adapters' PR
  paths or `RemediationControl.tsx` changes.
- MCP tools unchanged. `docs/agent-mcp.md` gains one link to `docs/agent-workflow.md`.
- Shared files: CLAUDE.md SPECKIT pointer, CHANGELOG `[Unreleased]`, `docs/release/ledger.toml` (one new
  claim, `AGENT-FIX-WORKFLOW`, evidence class `hermetic`).

## Complexity Tracking

None.
