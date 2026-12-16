# Data model: Agent fix workflow (spec 010)

All records are pydantic models serialized as JSON in the state directory
(`<state>/<connection_id>/<repo_id>/`). Nothing is stored in Hangar or in the checkout.

## Run (`run.json`)

| Field | Type | Notes |
|---|---|---|
| `mode` | `assess` \| `patch` \| `pr` | fixed at `assess` time; every later step checks it |
| `checkout` | path | the user's checkout (read-only to the workflow) |
| `remote`, `push_remote` | str | Git remote names |
| `connection_id`, `repo_id`, `default_branch`, `simulated` | from `hangar_resolve_repo` |
| `evaluation_id` | str | one evaluation for every page |
| `observed_revision` | str \| null | from findings |
| `remote_head` | str | `git rev-parse <remote>/<default>` after fetch |
| `evidence` | `current` \| `refreshed` \| `stale` \| `revision_unconfirmed` | |
| `findings` | list[AgentFinding] | every page, every determination |
| `plans` | dict[check_id, FixPlan] | one per `fail` |
| `classification` | list[Classification] | |
| `declarations` | list[FixDeclaration] | written by `declare` |
| `validation` | list[ValidationResult] | |
| `commits` | list[{sha, checks}] | |
| `pr` | {url, branch, draft} \| null | |

## Classification

`check_id`, `label`, `determination`, `kind`, `cls` (`locally_fixable`, `covered_by_pr`,
`blocked_missing_evidence`, `requires_maintainer`, or section `unknown`/`suppressed`/`working`/
`remediated`; a `pending` determination is `covered_by_pr`), `claimable_with_evidence`, `reason`, `evidence` (Hangar text), `untrusted_note` (repository text, quoted),
`pr_url`, `deep_link_url`, `next_action`.

## FixDeclaration (agent input, `declare --file plan.json`)

`check_id`, `files` (non-empty, repo-relative, no `..`), `depends_on` (check ids), `evidence_paths`
(required to claim report-kind/codeowners/security_md), `summary`.

## ValidationResult

`name` (`format`/`lint`/`build`/`test`/`check`/`check:<id>`), `source` (manifest), `outcome`
(`passed`/`failed`/`skipped`), `exit_code`, `seconds`, `detail` (tail of output, ≤ 2000 chars).

## ReportRow (report.json)

`check_id`, `status` (`local_success`, `awaiting_review`, `provider_verified`, `still_failing`,
`inconclusive`, `deferred`), `class`, `evidence`, `files`, `validation`, `pr_url`, `reason`,
`next_action`. See `contracts/report.schema.json`.
