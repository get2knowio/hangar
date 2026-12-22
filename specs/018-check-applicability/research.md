# Research: Check applicability (spec 018)

All findings verified against `main` @ `15030fa` (2026-12-22).

## R1 — Catalog audit: which of the 34 checks get a rule in v1

Criterion for a v1 rule ("obviously needs it"): the check is *about* an artefact or an account kind
that some repositories structurally do not have, AND today's outcome on such a repository is
dishonest (a pass by vacuity) or unremediable (a fail/unknown the repository can only clear by
acquiring something it has no reason to have). A check whose absence-of-subject outcome is the
best-practice gap itself (no CI → `ci_tests_on_pr` fails) is **not** a candidate: there the fail is
the finding.

### Proposed rules (7)

| Check | Applies when (fact) | Today on a repo without the subject | Why a rule |
|---|---|---|---|
| `pinned_deps` | `has_dockerfile` | **pass** ("no Dockerfile → pass", `OBSERVATIONS`) | Vacuous pass: nothing was pinned or checked. |
| `actions_pinned_sha` | `has_workflows` | **pass** (`_has_unpinned_action([])` false) | Vacuous pass. |
| `dangerous_workflow` | `has_workflows` | **pass** (`workflow_is_dangerous([])` false) | Vacuous pass. |
| `release_health` | `publishes_releases` | **pass** ("pass when there is no release") | Vacuous pass: "release behind main" is meaningless with no release. |
| `signed_releases` | `publishes_releases` | **fail** | The prompt's own example; a repo that publishes nothing has nothing to sign. |
| `lockfile` | `package_manifest` (root `package.json`, `pyproject.toml` or `Cargo.toml`) | **fail** | A docs/config repo has no dependencies to lock. Limited to ecosystems whose lockfile Hangar recognises (see R4). |
| `two_fa` | `org_owned` | **unknown / unavailable** forever (GitHub `/orgs/{owner}` 404) | A user account has no org 2FA policy; the unknown is unremediable and sits in every user-owned repo's denominator. |

### Considered and kept universal (27), with rationale

| Check | Why it stays universal in v1 |
|---|---|
| `dependabot_alerts` | A repository setting; cheap to enable everywhere; GitHub Actions are themselves dependencies the alerts cover. |
| `dependabot_security_updates` | Same as alerts. |
| `dependabot_updates` | Actions workflows are an ecosystem Dependabot/Renovate update; a repo with neither manifest nor workflow is rare. **Candidate for v2** (`package_manifest` OR `has_workflows`). |
| `cooldown` | Follows `dependabot_updates` (its detector keys off it). Same v2 candidate. |
| `dep_review` | The workflow's value tracks having dependencies; same v2 candidate as `dependabot_updates`. Kept universal so v1 stays the clear-cut set. |
| `dependency_graph` | A repository setting; the graph covers Actions too. |
| `sbom` | Arguably "publishes releases/artifacts", but SBOMs are also produced for deployed services that never cut a release. **Open question for the owner** (see plan § Open questions). |
| `binary_artifacts` | Applies to every tree. |
| `release_please` | A release-automation recommendation; making it depend on `publishes_releases` would exempt exactly the repos that should start. Kept universal. **Open question** whether non-releasing repos should be exempt. |
| `conventional` | Commit/PR-title hygiene applies to every repo. |
| `changelog` | Same tension as `release_please`. **Open question** (paired with it). |
| `ci_workflow_green` | Its fail text includes "not configured"; a repo with no workflows is `unknown/undeterminable` today — a detection gap, not applicability (`ci_tests_on_pr` already fails the absence). Recorded as a follow-up, not a rule. |
| `ci_tests_on_pr` | Absence of PR CI is the finding. |
| `branch_protection`, `codeowners`, `default_branch`, `signed_commits` | Governance applies to every repo. |
| `security_md`, `secret_scanning`, `code_scanning`, `workflow_permissions` | Security posture applies to every repo (`code_scanning` could one day depend on a CodeQL-supported language; GitHub's repo `language` is already read, but CodeQL also scans Actions, so no clean rule exists yet). `workflow_permissions` is a repo default that governs any future workflow. |
| `license`, `readme`, `description`, `templates`, `contributing` | Project metadata applies to every repo. |
| `readme_badges` | Its stack-specific MSRV requirement is already conditional *inside* the rule (`BadgeFacts.rust`); the check itself applies to every README. |

The prompt's other examples (an MSRV/Rust toolchain rule; a Python package preflight / PyPI publish
guard) are future **checks**; the fact vocabulary (R2) grows by one entry each when they land.

## R2 — Facts: provider-neutral vocabulary, derived by adapters

**Decision**: a `RepoTrait` StrEnum in `domain/models.py` (provider-neutral words only), with a
single-sourced `TRAITS: dict[RepoTrait, TraitInfo(label, description)]`. v1 members:
`has_dockerfile`, `has_workflows`, `publishes_releases`, `package_manifest`, `org_owned`.
Adapters record a `TraitObservation(value: bool | None, evidence: str, reason: UnknownReason | None)`
per trait on the snapshot (`Repo.traits`).

**Rationale**: mirrors how checks reference `Capability` (Constitution I): the domain says *what*
a fact means, the adapter says *how* it was observed. The catalog references facts by id, so a
rule is data (Constitution IV). Values are tri-state so an unreadable fact can never become "no"
(Constitution VIII).

**Alternatives rejected**: (a) a predicate function per check — code, not data, and hides the
evidence; (b) reusing `fails`/`unknowns` of other checks as facts (e.g. "dependabot_updates
absent") — couples checks and conflates a finding with a fact; (c) letting the operator declare a
repo's kind — the prompt forbids operator guesswork as the source.

## R3 — Where each fact comes from, and what it costs (FR-004/FR-005)

| Fact | GitHub source (already read) | Gitea source (already read) | New requests |
|---|---|---|---|
| `has_dockerfile` | Head-commit tree index (`Dockerfile` already in `_TREE_PATHS`); a truncated tree / no tree → the direct read `_files_group` already makes for `pinned_deps`. `_Files.read_text` returns `None` for absent **and** forbidden, so that one read gets a state-returning variant (present / absent / unknown); a second `exists()` call would add a probe | same (`_TREE_PATHS` has `Dockerfile`) | 0 |
| `has_workflows` | `TreeIndex.workflows` (non-empty → yes); truncated tree / no tree → the workflow listing `files.workflow_texts()` already performs | `_WORKFLOW_DIRS` listing already performed | 0 |
| `publishes_releases` | `GET …/releases/latest` (already read, conditional): a dict with `published_at` → yes; 404 → no; 403/other → undetermined | `GET …/releases/latest` already read | 0 |
| `package_manifest` | Tree index: add `package.json`, `pyproject.toml` to `_TREE_PATHS` (`Cargo.toml` is already there as `readme_badges.RUST_MARKER`). Presence only — **no blob read**. Looked up through a new non-probing `_Files.known_presence(path)` (index lookup, else the settled root listing, else `None`): `_Files.exists()` would probe the contents API when there is no tree | same | 0 (tree paths are free: the index filters the one tree already read) |
| `org_owned` | Repo body `owner.type == "Organization"` (body already read; on a 304 the previous snapshot's recorded fact is carried, as `_metadata_from_previous` does for metadata checks) | Not exposed on the repo body; reported **undetermined** with reason `unavailable` (Gitea has no org 2FA flag anyway, so `two_fa` keeps its `unavailable`) | 0 |

**Tree-less paths** (no readable head, #226 point 5): the root listing already settles every root path
when decisive; when it does not, the per-path probes `_files_group` already makes for `Dockerfile`
cover `has_dockerfile`, but **no new probe is added** for `package.json`/`pyproject.toml`: in that
shape `package_manifest` is *undetermined* (reason `undeterminable`) unless the root listing
answered. This keeps the head-less request count (13) unchanged.

**Proof**: `test_request_measurement.py::test_each_endpoint_is_read_at_most_the_locked_number_of_times`
and `test_sync_request_budget.py` must pass **unchanged** (no edits to their locked numbers). Adding
paths to `_TREE_PATHS` is also covered by `test_tree_reads.py` (the tracked set).

## R4 — `lockfile` rule scope

`_FILE_CHECKS["lockfile"]` recognises poetry, npm, yarn, pnpm, bun, uv and Cargo lockfiles only. If
`package_manifest` included `go.mod`/`Gemfile`/`composer.json`/`Pipfile`, those repos would keep
failing `lockfile` although they have `go.sum`/`Gemfile.lock`/… (a detection gap that exists today).
**Decision**: v1's `package_manifest` = root `package.json` | `pyproject.toml` | `Cargo.toml`; a repo
whose only manifest is another ecosystem's reads `lockfile` *not applicable* (better than today's
false fail, and stated in the evidence: "no package manifest of an ecosystem whose lockfile Hangar
recognises"). Follow-up issue: extend lockfile detection and the fact together.

**Resolved by #274**: lockfile detection and the fact were extended together to Go (`go.mod` →
`go.sum`), Ruby (`Gemfile` → `Gemfile.lock`), PHP (`composer.json` → `composer.lock`) and Pipenv
(`Pipfile` → `Pipfile.lock`), still from the tree index with no new request. One of those four
lockfiles counts only while its manifest is not known absent (`traits.MANIFEST_OF_LOCKFILE`), so
the no-tree fallback probes nothing new for a repository of another ecosystem.

## R5 — Determination & precedence

`domain.policy.determination(repo, check_id, remediations)` gains two steps and keeps its signature,
so every caller (repo detail, scorecard, overview via `score_breakdown`, catalog, fleet remediation,
verification, reconcile, agent findings, first run) inherits applicability without a new argument:

1. `check_id in repo.suppressions` → `suppressed` (unchanged).
2. `decide_applicability(repo, CATALOG[check_id])` → `Applicability(status, source, evidence, reason)`:
   - operator override present → `applies` / `not_applicable` (source `operator`);
   - no rule → `applies` (source `universal`);
   - rule: any fact yes → `applies`; else any undetermined → `undetermined`; else `not_applicable`
     (source `derived`).
   - `repo.traits is None` (legacy snapshot) → `undetermined` with evidence "Awaiting re-evaluation on
     the next sync"; the breakdown marks the repo `awaiting_evaluation` (R7).
3. `not_applicable` → `Determination.not_applicable`.
4. `undetermined` → if the detector reported the check unknown, that unknown and its reason;
   otherwise `unknown` / `applicability_undetermined`. (Overlay and detector pass/fail are not used.)
5. otherwise the existing overlay → fail → unknown → evaluated pass → not_evaluated chain.

The function stays pure over `Repo` + catalog. `Repo.applicability_overrides` (from the DB row, like
`accepted_checks`) carries overrides; a *fresh* snapshot built by `verification`/`reconcile` must be
given the stored overrides before `determination` is called (they copy `accepted_checks` the same
way — verify during implementation; add if missing).

## R6 — Breakdown arithmetic

`breakdown_from` already counts per determination. Changes:
- `not_applicable` counter + `not_applicable_ids` (ids, catalog order) — requires passing check ids
  alongside determinations (today it receives `(det, reason)` tuples). **Decision**: the tuple
  becomes a small `CheckOutcome(check_id, det, reason, applicability_source)` NamedTuple; all three
  callers already have the id in hand.
- `denominator = enabled − suppressed − not_applicable`; `numerator` unchanged (a not-applicable
  check can never reach it).
- `applicability_overrides`: ids whose decision came from an operator override (either direction).
- preview: a preview check that is not applicable counts in `preview_not_applicable`, not `preview`.
- New unmeasured reason? **No**: "every check suppressed or not applicable" maps to the existing
  `all_suppressed`? That would mislabel. **Decision**: add `UnmeasuredReason.none_applicable` when
  `denominator == 0` and `not_applicable > 0` (else `all_suppressed`). Contract enum grows by one.

## R7 — Legacy snapshots (FR-014)

Precedent: `evaluated IS NULL` → `awaiting_evaluation` (#204, migration `c05e7a1b9d42`).
**Decision**: `awaiting_evaluation = repo.evaluated is None or repo.traits is None`. A legacy row's
score is `null` / `awaiting_evaluation` for at most one sync interval after the upgrade; counts and
coverage still show. Rejected: computing the figure without applicability for one cycle (would show
vacuous passes, then jump), or forcing every rule-bearing check unknown (a misleading dip).

## R8 — Overrides: storage, API, history

- **Storage**: `repos.applicability_overrides` JSON column `{check_id: {"decision": "applies" |
  "not_applicable", "reason": str, "by": actor, "at": iso}}` — same pattern as `accepted_checks`
  (composite key → connection-scoped; moves with `rename_repos`' row update; deleted with the row; sync
  never writes it). Rejected: a separate table (more code for the same guarantees); `.hangar.json`
  (repo-maintainer channel; needs a commit per repo; deferred).
- **API** (mirrors #263 acceptance, which the owner wanted usable beyond one repo):
  `POST /api/v1/applicability/overrides/preview` (dry run) and `POST /api/v1/applicability/overrides`
  with `{check_id, decision, reason, repos: [{connection_id, repo_id}, …]}`;
  `POST /api/v1/applicability/overrides/clear[/preview]` with `{check_id, repos}`. Impact reuses
  `catalog_acceptance`'s `RepoImpact`/`FleetFigure` shapes and `score_breakdown`.
- **History**: one `score_set_events` row per repository changed, `scope="repo"`, `added`/`removed`
  naming the check, annotation e.g. `−1 check (pinned_deps: not applicable, operator: "Test
  fixture image")` / `+1 check (signed_releases: applies, operator)` / `override cleared
  (pinned_deps)`. The reason is stored in the annotation (bounded at 512 chars like today's column).
- Validation: unknown check → 404 `unknown_check`; blank reason → 422; `applies` on a check without
  a rule → 422 `no_rule`; unknown repo → 404; ≤ 500 repos per request (bounded like bulk plans).

## R9 — Upgrade announcement (FR-026)

Migration `a3d5…_check_applicability` (head after `e7f1a3c5b9d2`): adds `repos.traits` (JSON,
nullable, no backfill) and `repos.applicability_overrides` (JSON, nullable), and — **only if the
`policy` table holds a row** (an existing install; a fresh install's chain runs before seeding) —
inserts one `score_set_events` row: actor `hangar upgrade`, scope `install`, empty `added`/`removed`,
annotation `Applicability rules introduced: pinned_deps, actions_pinned_sha, dangerous_workflow,
release_health, signed_releases, lockfile, two_fa now count only where they apply`. Downgrade drops
the two columns and deletes that event by annotation prefix.

## R10 — UI shape

- `frontend/src/lib/status.ts`: `not_applicable` glyph `–` (en dash), label *Not applicable*, tone
  `neutral`; unknown reason label *applicability undetermined*; breakdown tooltip part
  `K not applicable`. Labels for facts come from the contract (`traits[].label` sent by the API,
  single-sourced from `TRAITS`), not a frontend map.
- Repo Detail: findings with `status: not_applicable` render in their group with the evidence and a
  source chip (*derived* / *operator: reason*); an *Applicability* action (Applies / Does not apply /
  Clear override) opens `ApplicabilityOverride.tsx` (reason field required, impact preview, confirm);
  a collapsible *Repository facts* panel lists `traits`.
- Scorecard: matrix cell glyph; header `not_applicable_count` per check in the tooltip.
- Catalog: *Applies to* line per check from `applicability.description`, `not_applicable_count`,
  `override_count`, and an *Overrides…* action opening the same component in multi-repo mode (repo
  multi-select from `GET /api/v1/fleet/scorecard` rows).

## R11 — Ledger

New claim `CHECK-APPLICABILITY` (unverified; mocked tests; missing proof = a packaged sync of a real
docs-only repo and a real repo with a Dockerfile on GitHub, plus one Gitea repo). Touch
`README-HONEST-UNKNOWN` (adds `applicability_undetermined`), `README-HANGAR-JSON` (n/a is distinct
from suppression) and `SC-002` (implementation list) with no status change. Re-render `LEDGER.md`
and run `scripts/release_ledger.py check`.

## R12 — Operator rehearsal

`scripts/release/operator_rehearsal.py` `score_reconciles` recomputes a repo's denominator from Repo
Detail's checks; it must subtract `not_applicable` findings and check `score.not_applicable` and
`not_applicable_ids` agree (its contract row in `specs/017-go-no-go-rehearsal/contracts/operator-rehearsal.md`
and `backend/tests/unit/test_operator_rehearsal.py` updated).
