# How a Hangar score is computed — and how to trace it

Every percentage Hangar shows can be taken apart into the findings it was computed from, and
every finding can be traced to the check definition and the provider observation behind it.
This page is the operator's reference for that trace. The per-check inventory (id, provider,
observation, required grant, fallback, available action) is generated from the registry into
[`checks.md`](checks.md) and checked in CI, so it cannot silently drift from the code.

## The trace: Overview → Scorecard → Repo Detail → catalog

| Surface | What it shows | Where it comes from |
|---|---|---|
| **Overview** — Compliance tile | Fleet compliance: the mean of the **measured** repos' scores, e.g. `76%` · *avg of 3 measured*. Shows `—` · *not measured* when no repo is measured. | `GET /api/v1/fleet/overview` → `summary.compliance_pct`, `summary.measured_repo_count`, `summary.compliance_unmeasured_reason` |
| **Overview** — repo table | Each repo's score; hover for `numerator ÷ denominator scored · coverage N% · K suppressed`. Unmeasured repos read *not measured*, never 0% or 100%. | `repos[].hygiene_pct`, `repos[].score` |
| **Scorecard** | The same fleet number with *mean of N measured repos*, the repo × check matrix (glyph per finding), and the per-repo score with the same tooltip. | `GET /api/v1/fleet/scorecard` → `compliance_pct`, `rows[].score`, `rows[].cells` |
| **Repo Detail** | The score, its breakdown (`26 ÷ 30 scored · coverage 97%`), remediations in flight, unknowns grouped by reason, a stale marker, and each finding's determination with a link to its catalog entry. | `GET /api/v1/repos/{connection}/{id}` → `score`, `check_groups[].checks[].determination` / `unknown_reason` / `evidence` |
| **Catalog** (`/catalog#check-<id>`) | The check's id, tier, and *How it is observed* — per provider: the observation, the grant it needs, what is reported when it cannot be read, and the best available action. | `GET /api/v1/catalog` → `checks[].observations` (same data as [`checks.md`](checks.md)) |

All three fleet surfaces compute from one function (`domain.policy.breakdown_from`), so the
Overview, Scorecard and Repo Detail numbers for a repo are the same number by construction.
`backend/tests/integration/test_explainable_scores.py` proves it against a hand-calculated
fixture before and after a refresh, and the frontend renders the same fixture
(`frontend/tests/unit/explainable-scores.test.tsx`).

## Determinations — what each finding rests on

Each (repo, enabled check) pair has exactly one determination. The scorecard glyph is the
coarse status; the determination says *why*.

| Determination | Glyph | Meaning | Counts toward |
|---|---|---|---|
| `verified_pass` | ● pass | The provider was read this sync and the check passed. | numerator |
| `remediated` | ● pass | A **simulated** fix on a demo connection (no provider exists to read). Shown as *Simulated fix (demo)*. A live connection never produces it: a merged PR or applied setting is evidence only, and the finding keeps the snapshot's determination until a fresh read passes it (spec 009). | numerator |
| `pending` | ◐ | A fix PR is open. Not a pass until it merges. | denominator only |
| `working` | ◐ | A remediation is being submitted. | denominator only |
| `fail` | ✕ | The provider was read and the check failed. | denominator only |
| `unknown` | ○ | Hangar could not determine the result — see the reason below. Never shown as a pass. | denominator only |
| `suppressed` | ⊘ | The repo opted out via `.hangar.json`. | neither |

### Why a finding is unknown

| Reason | Meaning | What to do |
|---|---|---|
| `missing_permission` | The connection lacks the grant this check needs (or the provider returned 403). | Grant the capability listed for the check in [`checks.md`](checks.md). |
| `unavailable` | The provider has no such feature (e.g. Dependabot alerts on Gitea). | Nothing; it is a provider limit. |
| `undeterminable` | The provider answered but the answer could not be interpreted (truncated tree, unexpected body, no CI runs yet). | Usually resolves on a later sync. |
| `not_evaluated` | No detector on this provider reports the check, or the repo has not been read since Hangar learned to record what it evaluated. | Wait for the next sync, or see the provider's row in [`checks.md`](checks.md). |

A check is a verified pass **only** if the last interrogation actually evaluated it. A check
the provider adapter never reported is `unknown / not_evaluated`, not a pass (#204).

### Stale

A repo whose last successful read is older than the sync interval (`stale_after_seconds`,
900s by default) is marked **stale** on Repo Detail and in its score tooltip. Stale does not
change the number — it tells you the number describes an older read.

## The score

For one repo, with the active policy:

```
enabled      = checks enabled in the policy
suppressed   = enabled checks the repo ignores via .hangar.json
denominator  = enabled − suppressed
numerator    = verified_pass + remediated
score        = round(numerator ÷ denominator × 100)
coverage     = round((denominator − unknown) ÷ denominator × 100)
```

Unknowns stay in the denominator: a check Hangar cannot see lowers the score rather than
being dropped from it, so lost access can never raise a score. **Coverage** says how much of
the denominator was actually determined.

### When there is no score

A score is only shown when something was measured. Otherwise the API returns `null` with a
reason and the UI shows `—` / *not measured*:

| Reason | When |
|---|---|
| `no_enabled_checks` | The policy enables no checks. |
| `all_suppressed` | Every enabled check is suppressed by `.hangar.json`. (Previously reported as 100%.) |
| `nothing_determined` | Every remaining check is unknown — coverage 0%. |
| `awaiting_evaluation` | The repo's snapshot predates Hangar recording what each read evaluated (stored before the `c05e7a1b9d42` migration). Its passes are unknown until the next sync, so a percentage from its fails alone would understate it. |
| `no_repos` | Fleet level: there are no repos in scope. (Previously reported as 0%.) |
| `no_measured_repos` | Fleet level: repos exist but none is measured. |

**Fleet compliance** is the rounded mean of the measured repos' scores; unmeasured repos are
excluded and counted separately (`measured_repo_count` vs `repo_count`). **Clear** counts
measured repos scoring 85% or more.

## `.hangar.json` — validation, reasons and re-evaluation

A repo may commit `.hangar.json` at the root of its default branch:

```json
{ "version": 1, "ignore": [{ "check": "security_md", "reason": "Mirror of upstream" }, "changelog"] }
```

- **Validation.** The file is untrusted repo content and parsing never fails a sync. Invalid
  JSON or a non-object suppresses nothing. An `ignore` entry must be a catalog check id (bare
  string or `{"check": id, "reason": text}`); unknown ids and malformed entries are dropped.
  A non-string `reason` is treated as empty.
- **Reasons.** The reason is shown as the suppressed finding's evidence; with no reason,
  Repo Detail shows *Suppressed by .hangar.json*.
- **Re-evaluation after removal.** Suppressions are read on every sync. Remove an entry (or
  the file) and the next sync evaluates the check normally — it comes back as a verified
  pass, a fail or an unknown with a reason, never as an assumed pass.
- Reading the file needs the connection's file-read grant; without it no suppressions are
  seen (nothing is guessed).

`backend/tests/integration/test_hangar_json_resync.py` covers apply → remove → re-evaluate and
the malformed-file case.

## Dependency facts are separate checks

Dependency security is four independent facts, and Hangar does not let one stand in for
another:

| Fact | Check | How it is observed (GitHub) |
|---|---|---|
| Dependency review **workflow present** | `dep_review` | The `dependency-review-action` appears in a workflow file. |
| Dependency **graph** enabled | `dependency_graph` | `GET /repos/{o}/{r}/dependency-graph/compare/{head}...{head}` — see below. |
| Dependabot **alerts** enabled | `dependabot_alerts` | `GET /repos/{o}/{r}/vulnerability-alerts`. |
| Dependabot **security updates** enabled | `dependabot_security_updates` | `security_and_analysis.dependabot_security_updates`. |

### The dependency graph (#110)

`dep_review` passes when the workflow is present. The dependency-review action also needs the
repository's dependency graph enabled, and that is the separate `dependency_graph` check. It
asks the compare endpoint the action itself calls for the head commit against itself, with
the `contents: read` grant the file checks already use:

- `200` → the graph answered → **pass**.
- `403` whose message names the dependency graph, on a **public, non-fork** repository →
  **fail**.
- `403` on a **private or forked** repository → `unknown` (undeterminable). GitHub gives the
  same refusal there when GitHub Advanced Security is off, so it does not say whether the graph
  is off.
- A `403` that does not name the dependency graph (a refused grant) → `unknown` (missing
  permission); an empty default branch, a `404` or anything else → `unknown` (undeterminable).

It is never inferred from `dependabot_alerts`: the vulnerability-alerts toggle can be on while
the graph is off. The fix is a deep link to the repository's security settings; no REST write
reliably enables the graph per repository. The disabled case has not yet been observed on a
real account ([#255](https://github.com/get2knowio/hangar/issues/255)).
