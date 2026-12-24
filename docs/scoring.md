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
| `not_applicable` | – | The check does not apply to this repository — derived from its facts, or set by an operator override (see [Applicability](#applicability)). Never a pass. | neither |

### Why a finding is unknown

| Reason | Meaning | What to do |
|---|---|---|
| `missing_permission` | The connection lacks the grant this check needs (or the provider returned 403). | Grant the capability listed for the check in [`checks.md`](checks.md). |
| `unavailable` | The provider has no such feature (e.g. Dependabot alerts on Gitea). | Nothing; it is a provider limit. |
| `undeterminable` | The provider answered but the answer could not be interpreted (truncated tree, unexpected body, no CI runs yet). | Usually resolves on a later sync. |
| `not_evaluated` | No detector on this provider reports the check, or the repo has not been read since Hangar learned to record what it evaluated. | Wait for the next sync, or see the provider's row in [`checks.md`](checks.md). |
| `applicability_undetermined` | The check has an applicability rule and the repository fact it depends on could not be read, so Hangar cannot tell whether the check applies — it stays applicable and unknown. Under an *applies* override it also names a pass withheld because the fact the check inspects could not be read. | See the fact's reason on Repo Detail (*Repository facts*); grant the read. |
| `override_without_subject` | An operator override says the check applies, but the repository's facts say it has nothing for the check to inspect (e.g. `pinned_deps` forced on a repo with no Dockerfile). Nothing was verified, so no pass is shown. | Add what the check inspects, or clear the override. |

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
             + preview checks this repo accepted into its own score
suppressed   = enabled checks the repo ignores via .hangar.json
not_applicable = enabled, unsuppressed checks that do not apply to this repo
denominator  = enabled − suppressed − not_applicable
numerator    = verified_pass + remediated
score        = round(numerator ÷ denominator × 100)
coverage     = round((denominator − unknown) ÷ denominator × 100)
preview      = preview checks evaluated for the repo — in neither numerator nor denominator
```

The breakdown names the excluded checks: `not_applicable_ids` lists them, and
`applicability_overrides` names the scored checks an operator override decided.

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
| `none_applicable` | Every enabled, unsuppressed check is not applicable to the repo. |
| `awaiting_evaluation` | The repo's snapshot predates Hangar recording what each read evaluated (stored before the `c05e7a1b9d42` migration). Its passes are unknown until the next sync, so a percentage from its fails alone would understate it. |
| `no_repos` | Fleet level: there are no repos in scope. (Previously reported as 0%.) |
| `no_measured_repos` | Fleet level: repos exist but none is measured. |

**Fleet compliance** is the rounded mean of the measured repos' scores; unmeasured repos are
excluded and counted separately (`measured_repo_count` vs `repo_count`). **Clear** counts
measured repos scoring 85% or more.

## Applicability

Not every check fits every repository: a repo with no Dockerfile has no base images to pin, and
a repo that publishes no releases has no release to sign. Before spec 018 such a check either
passed vacuously (inflating the score) or failed (deflating it). Now a check can carry an
**applicability rule** — catalog data, listed as *Applies to* in [`checks.md`](checks.md) — and
counts only where the rule holds. Every other check applies to every repository.

| Check | Applies to (any one fact true) |
|---|---|
| `pinned_deps` | `has_dockerfile` — a Dockerfile at the repository root |
| `actions_pinned_sha`, `dangerous_workflow` | `has_workflows` — at least one workflow file |
| `release_health`, `signed_releases` | `publishes_releases` — the provider reports a published release (`releases/latest`; a repo with only prereleases or drafts reads *no*, since that read answers 404 for them) |
| `lockfile` | `package_manifest` — a root `package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `Gemfile`, `composer.json` or `Pipfile`: the manifests of the ecosystems whose lockfile Hangar recognises (npm, yarn, pnpm, bun, poetry, uv, Cargo, `go.sum`, `Gemfile.lock`, `composer.lock`, `Pipfile.lock`; one of the last four counts alongside its own manifest) |
| `two_fa` | `org_owned` — the owner is an organization, not a user account |
| `secret_scanning`, `dep_review`, `private_vulnerability_reporting` | `public` — the provider reports the repository public (not private or internal); see [Public vs private repositories](#public-vs-private-repositories) |

`changelog`, `release_please`, `sbom`, `dependabot_updates` and `cooldown` stay universal:
they are hygiene every repository is expected to have.

### Repository facts

Each sync records the facts above with the read that established them (Repo Detail lists them
under *Repository facts*; `GET /api/v1/repos/{connection}/{repo}` → `traits`). They come from
reads the sync already makes — the tree listing, the Dockerfile read, the workflows listing,
the latest-release read and the repository body — so **no new provider request** is spent on
them ([`sync-cost.md`](sync-cost.md)). Each fact is `true`, `false` or **undetermined** (the read
was refused, truncated or failed), with evidence and, when undetermined, the reason.

### How a check's applicability is decided

In order, the first that answers wins:

1. **Suppressed** by `.hangar.json` — the check is suppressed, as before.
2. An **operator override** for this (connection, repo, check) — `applies` or `not_applicable`.
3. The **rule**: any named fact `true` → applies; every named fact `false` → **not
   applicable**; otherwise (some fact undetermined, none true) → **undetermined**.
4. No rule → applies (universal).

A check that applies is scored exactly as before. A **not applicable** check is in neither the
numerator nor the denominator and never counts as a pass. An **undetermined** one stays in the
denominator as `unknown` (the detector's own unknown reason if it reported one; otherwise
`applicability_undetermined`), so lost access can never raise a score by hiding a check. A repo
stored before the facts existed shows them as *awaiting re-evaluation* and is `awaiting_evaluation`
until its next sync.

### Operator overrides

An operator can override a check's applicability either way — *does not apply here* or
*applies here* — for one repo (Repo Detail → *Applicability…*) or chosen repos (catalog →
*Overrides…*), always with a **reason** (required, at most 500 characters). Any check can be
marked not applicable; marking a universal check *applies* answers `422 no_rule`, since it
already applies everywhere. As with accepting a preview
check, the change opens on its **impact** (`POST /api/v1/applicability/overrides/preview`,
which changes nothing) and applies on confirm (`POST /api/v1/applicability/overrides`); an
override is cleared the same way (`…/clear/preview`, `…/clear`). Overrides are stored in Hangar,
never on the provider, survive every sync, and are not reachable with an agent token.

An *applies* override decides that the check **counts**; it does not supply what the check
inspects. What it does on a repository the rule leaves out is each check's rule's to say
(`override_effect` in the catalog API: `withhold_vacuous_pass`, `evaluate` or `no_subject`).
For a rule whose fact names the thing the check inspects (a Dockerfile, a workflow, a
release, a manifest, an owning organization), a pass under one is shown only when the
repository's facts say the subject is there:

- facts say **no** (e.g. no Dockerfile, no workflow file, no release) → `unknown /
  override_without_subject` — a detector that found nothing to fail found nothing at all;
- facts **undetermined** (the read was refused or truncated) → `unknown /
  applicability_undetermined`, unless the detector recorded its own unknown reason for the
  unread evidence (a refused Dockerfile or latest-release read is `missing_permission`, an
  unlistable workflow directory `undeterminable`), which stands;
- a recorded **fail** stands either way: it is evidence, not vacuity.

A rule that only **scopes** a check is different (`evaluate`): the paid-feature rules on
`secret_scanning` and `dep_review` say nothing about what the check inspects — a private
repository still has a secret-scanning setting and a workflow directory to read. Under an
*applies* override on a private (or visibility-unread) repository those checks are evaluated
exactly as on a public one: the detector's pass is a pass, its fail a fail, its unknown an
unknown. That is how an operator opts a private repository into a paid feature
([below](#public-vs-private-repositories)).

A rule can also say the feature **does not exist** outside it (`no_subject`):
`private_vulnerability_reporting` on a private repository. GitHub has no such setting there, so
an *applies* override on a private repository is `unknown / override_without_subject` whatever
the detector recorded — never a fail whose fix cannot run. (Visibility unread: a fail stands and
a pass waits, as for a subject-naming rule.)

So an override can lower a score or leave it alone, but it never raises one by passing what was
never read (Constitution VIII). It is accepted at preview and apply time whatever the facts say
— they change between syncs (a Dockerfile may be added tomorrow), so the guard is in the
determination every surface reads, not in a point-in-time refusal.

A not-applicable check is not remediable: remediation preview and apply answer
`409 not_applicable`, bulk plans exclude it (`not_applicable`), and an agent finding for it
carries the applicability evidence and hands off to the operator.

### Score history

Each override set, changed or cleared writes one score-history entry per affected repo, e.g.
`-1 check (pinned_deps: not applicable, operator: "Images are built in the platform repo")`
or `+1 check; override cleared (pinned_deps)`. Upgrading to the release that introduced the
rules writes one install-wide entry, so the score change it causes reads as a rule change:
*Applicability rules introduced: pinned_deps, actions_pinned_sha, dangerous_workflow,
release_health, signed_releases, lockfile, two_fa now count only where they apply*.
Upgrading to catalog version 3 writes one more: *Catalog v3: secret_scanning and dep_review now
count only on public repositories (paid add-ons on private ones);
private_vulnerability_reporting added in preview*.

### Public vs private repositories

Some security features are free on public repositories and **paid** on private ones. A private
repository that leaves a paid add-on off has made a purchasing decision, not a hygiene mistake,
so from catalog version 3 these checks apply to **public repositories only** — on a private (or
`internal`) repository they are **not applicable**: in neither the numerator nor the
denominator, and never a pass.

| Check | Why public-only |
|---|---|
| `secret_scanning` | Secret scanning and push protection (GitHub Secret Protection) are free on public repositories and a paid add-on on private ones. |
| `dep_review` | The dependency-review action runs free on public repositories; on a private one it needs GitHub's paid code-security add-on. |
| `private_vulnerability_reporting` | GitHub offers private vulnerability reporting on public repositories only. |

`dependency_graph` and `dependabot_alerts` stay universal: both are free on private
repositories.

**Opting a private repository in.** If you pay for the add-on, mark `secret_scanning` or
`dep_review` *applies here* on that repository (Repo Detail → *Applicability…*, or catalog →
*Overrides…* for several repos) with a reason such as "We pay for Advanced Security". The check
is then evaluated normally on it — see [Operator overrides](#operator-overrides). There is no
fleet-wide switch: the override is per repository, recorded with who set it and why.
`private_vulnerability_reporting` cannot be opted in: the feature does not exist on a private
repository, so an override there reads `override_without_subject`.

Whether a repository is public comes from the repository read the sync already makes
(`visibility`, else `private`; on Gitea `private` and `internal`, and a repository whose
organization is private or limited — `owner.visibility`, when the read carries it — is not
public). When that read does not say, the fact is undetermined and these checks stay in the
denominator as `unknown` (`applicability_undetermined`), as for any other fact. On a repository
the read says is not public, Hangar does not request the private-vulnerability-reporting setting
at all.

Gitea has no paid tier, but `dep_review` is public-only there too, for one rule across
providers: a private Gitea repository is not scored on the dependency-review workflow unless
opted in. (Gitea reports `secret_scanning` and `private_vulnerability_reporting` `unknown`,
`unavailable`, either way.)

**Upgrading.** A snapshot stored before catalog version 3 has no `public` fact; until the next
sync records it, the repository's figure shows *awaiting evaluation* rather than dropping on
checks nobody has yet decided apply. Demo repositories, which are never synced, get the
fixture's fact at startup.

## Catalog versions and preview checks

The check catalog is versioned (issue [#263](https://github.com/get2knowio/hangar/issues/263)).
Each check records the catalog version it was introduced in, and the stored policy records the
version it was last reviewed against (`catalog_version`). The 33 checks that existed when
versioning started are **version 1**; `readme_badges` is **version 2**.

### Preview

A catalog check the stored policy has **no entry for** is in **preview**. That is what every
check added after your policy was last reviewed looks like after an upgrade.

- It is **evaluated** on every sync, and its findings appear on Repo Detail, labelled
  *Preview · not scored*. Failures stay visible (the Scorecard lists preview checks and their
  failure counts; the catalog shows a fail count per check).
- It is in **neither the numerator nor the denominator**. The breakdown reports it separately:
  `preview` counts the repo's preview checks and `preview_fail` how many of them failed. A
  preview check is never counted as a pass.
- A check the policy has an entry for keeps that entry's state: `enabled` (scored) or
  `disabled` (not evaluated into anything).

A new install's policy scores the checks of the **baseline** catalog version (1) and nothing
later, so a fresh install and an upgraded install report the same scored set. Before
versioning, a fresh install enabled every catalog check on first read while an older install
silently treated a check it had no entry for as disabled — `dependency_graph` (#110) was hidden
on every install created before it shipped. Under the new rule `dependency_graph` is in preview
on those installs, and `readme_badges` (v2) and `private_vulnerability_reporting` (v3) are in
preview everywhere until accepted.

The catalog page shows **"N new checks since your policy"** with each preview check's group and
tier (`GET /api/v1/catalog` → `new_checks`, `preview_count`, `catalog_version`,
`policy_catalog_version`).

### Accepting a preview check into the score

Accepting is an operator action (Constitution II). Hangar never does it on upgrade. There are
three scopes:

| Scope | What changes | When to use it |
|---|---|---|
| `install` | Every policy gets an enabled entry for the check, and the policy's `catalog_version` moves forward once every check up to a version has an entry. | The usual case: adopt the new check fleet-wide. |
| `policy` | One named policy (`policy_id`, default `default`). With a single policy this is the same change as `install`; the scope exists so a multi-policy model needs no new endpoint. | Once there is more than the default policy. |
| `repo` | The named repos score the check; every other repo keeps it in preview. | Piloting a check where it is known to fit, before the rest of the fleet. |

Before confirming, the UI shows the **impact**: which repos' scored sets change, each repo's
score before and after and the difference, and the fleet compliance before and after
(`POST /api/v1/policy/acceptance/preview`, which changes nothing). Confirming is
`POST /api/v1/policy/acceptance` with the same body. A per-repo acceptance can be withdrawn
(`POST /api/v1/policy/acceptance/withdraw`, with its own dry run). Toggling a preview check on
or off in the catalog (`PATCH /api/v1/policy`) also gives it a policy entry.

Wherever repos are scored against different sets of checks, the breakdown says so:
`repo_accepted` names the preview checks a repo scores beyond the policy, and Repo Detail marks
those findings *Accepted for this repo*. Narrower scopes are for rollout, not for leaving
repos permanently behind: the fleet figure averages repos whose denominators may differ, and
each repo's breakdown names its difference.

### Score history annotations

Every change to a scored check set is recorded with who made it and when, and an annotation
such as `+1 check (readme_badges)` (`GET /api/v1/policy/history`; Repo Detail shows the entries
that apply to that repo as `score_history`). A drop caused by a new rule then reads as a rule
change, not as repos getting worse. Hangar keeps no time series of scores today, so these
entries are the score history: each one marks the point where the scored set changed. They are
written for an acceptance at any scope, a withdrawal, and a policy toggle that adds or removes a
scored check (a target change writes none).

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
