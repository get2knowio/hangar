# Implementation Plan: Check applicability — score a repository only on the checks that fit it

**Branch**: `018-check-applicability` | **Date**: 2026-12-22 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/018-check-applicability/spec.md`

## Summary

Add a provider-neutral vocabulary of **repository facts** (`RepoTrait`: has a Dockerfile, has CI
workflows, publishes releases, has a package manifest, owned by an organization), derived by each
adapter from reads the sync already makes and stored tri-state (yes / no / undetermined + evidence)
on the snapshot. A catalog check may declare `applies_when` (any-of facts) as data. The one
determination function gains two steps — operator override, then derived applicability — so every
surface inherits `not_applicable` (excluded from numerator and denominator, never a pass) and
`unknown / applicability_undetermined` (kept in the denominator) without new call-site logic.
Operators set or clear overrides per (connection, repo, check) for many repos at once, with a
required reason, a dry-run impact and a score-history entry. Seven existing checks get rules
(research R1). No new provider request (R3).

## Technical Context

**Language/Version**: Python 3.12+ (CI/image 3.14); TypeScript (React SPA)

**Primary Dependencies**: FastAPI, Pydantic v2, SQLAlchemy async + Alembic, githubkit/httpx (unchanged); React + shadcn/ui, vitest, Playwright

**Storage**: SQLite (Postgres documented); one migration adding `repos.traits` and
`repos.applicability_overrides` (JSON, nullable) after head `e7f1a3c5b9d2`, plus a conditional
upgrade-announcement row in `score_set_events`

**Testing**: pytest (respx-mocked providers, `SyncService`, TestClient), vitest, `scripts/check_inventory.py check`, `scripts/release_ledger.py check`

**Target Platform**: the Hangar container image (linux/amd64, linux/arm64)

**Project Type**: web service + SPA (`backend/`, `frontend/`)

**Performance Goals**: 0 new provider requests per repo (FR-005); read paths stay one pass over
repos × checks (applicability is O(1) per (repo, check) over in-memory snapshot data)

**Constraints**: Constitution I (no platform word in domain — facts are neutral, adapters derive),
IV (rules are catalog data), VI (no new read; 304 carry-forward), VII (contract + generated types),
VIII (undetermined never becomes "no"; not-applicable never a pass)

**Scale/Scope**: ~5 domain/service modules, 2 adapters + demo seed, 1 migration, 4 endpoints,
3 screens + 1 component, ~8 test modules, 6 docs, ledger

## Grounding (verified against `main` @ `15030fa`)

| Anchor | Finding | Consequence |
|---|---|---|
| `domain/policy.py` `determination()` | Order: suppression → overlay → fails → unknowns → evaluated pass → `not_evaluated`. Pure over `Repo`; every surface calls it. | Insert override + applicability after suppression (R5); callers unchanged. |
| `domain/policy.py` `breakdown_from()` | Takes `(det, reason)` tuples; `denominator = enabled − suppressed`; `all_suppressed` when 0. | Needs check ids → `CheckOutcome` tuple; new counters; `none_applicable` (R6). |
| `domain/policy.py` `score_breakdown`, `repo_scored_checks`, `repo_preview_checks` | Preview (#264) counted separately via `preview=` list. | `preview_not_applicable` split from that list. |
| `domain/models.py` `Check`, `Repo`, `ScoreBreakdown`, enums | `Check` has `introduced_in`; `Repo` has `accepted_checks`, `check_details`; enums are contract-mirrored. | Add `applies_when`, `traits`, `applicability_overrides`, enum members (data-model.md). |
| `domain/checks/{supply_chain,release,security}.py` | `pinned_deps`, `lockfile`, `actions_pinned_sha` (supply chain); `release_health`, `signed_releases` (release); `two_fa`, `dangerous_workflow` (security). | Rules are 7 data edits. |
| `providers/github/detection.py` `interrogate_repo`, `_dynamic_checks`, `_TREE_PATHS`, `_files_group`, `_workflows_group`, `_release_group`, `_metadata_from_previous`, `OBSERVATIONS` | Tree read once (#226); `Dockerfile`/`Cargo.toml` tracked; `releases/latest` read; repo body read (304 → previous). `pinned_deps`/`release_health` observations say "→ pass" on absence. | Derive facts in place; add `package.json`, `pyproject.toml` to `_TREE_PATHS`; observation texts change from "→ pass" to "not applicable". |
| `providers/gitea/detection.py` (`_TREE_PATHS` l.118, `_WORKFLOW_DIRS` l.115, `_release_group` l.565, `OBSERVATIONS`) | Same shape as GitHub. `two_fa` is `unavailable` on Gitea. | Same derivation; `org_owned` undetermined (`unavailable`). |
| `providers/tree.py` `TreeIndex.lookup` | `None` when truncated/untracked. | Facts map `None` → undetermined. |
| `providers/demo.py`, `persistence/seed.py` `seed_if_empty` | Demo interrogation returns the seeded snapshot. | Seed facts on demo snapshots. |
| `services/repo_detail.py` `build_repo_detail` | Builds per-check dicts + `breakdown_from`. | Add `applicability` per check, `traits` list. |
| `services/scorecard.py` `build_scorecard` | One pass; `fail_count`, roll-up from statuses. | `not_applicable` cells; counts. |
| `services/overview.py` | `score_breakdown`. | Inherits. |
| `api/catalog.py` `/catalog` | Per-check `fail_count`, `pass_count` from `effective_status`. | Add `applies_when`, `not_applicable_count`, `override_count`. |
| `services/catalog_acceptance.py` `_repo_impact` (l.167), `_impact_from`, event writing | Impact/`RepoImpact`/`FleetFigure`/`score_set_events`. | Extract the per-repo impact into a shared helper reused by overrides (no duplicate). |
| `persistence/models.py` `RepoRow`; `persistence/repositories.py` `rename_repos` (row `UPDATE … id`), `set_repo_acceptance`; `services/sync.py` upsert (~l.552) | Rename moves the whole row; sync writes `check_details` but never `accepted_checks`. | Same treatment for the new columns. |
| `services/fleet_remediation.py` (plan l.289, execute l.778) | Excludes `suppressed`; `det is not fail` → skipped. | `not_applicable` exclusion + outcome before the generic branch. |
| `api/repos.py` `remediate`, `remediation-preview` | No determination gate today. | 409 `not_applicable`. |
| `services/agent_findings.py` `_STATE_GUIDANCE`, determination map (l.401); `services/agent_fix_pr.py` (`not_fixable`); `services/verification.py` `_VERDICT` (l.393); `services/remediation_reconcile.py` (l.70) | Exhaustive per-determination maps. | Add `not_applicable` entries (a missing entry would `KeyError`/fall to `unconfirmed`). Fresh snapshots must carry stored overrides (R5). |
| `services/first_run.py` l.128 | Uses `determination`. | Inherits; verify its step copy. |
| `api/__init__.py` `api_router` | One include per router. | Include the new `applicability` router. |
| `providers/inventory.py`, `scripts/check_inventory.py`, `docs/checks.md` | Generated inventory, CI-checked. | Render *Applies to*. |
| `scripts/release/operator_rehearsal.py` `score_reconciles` (l.97) | Reconciles Repo Detail. | Account for not-applicable (R12). |
| `frontend/src/lib/status.ts`, `screens/{RepoDetail,Scorecard,Catalog}.tsx`, `components/{ScorecardMatrix,CheckAcceptance}.tsx` | Status glyph/label switch; preview UI pattern from #264. | New status, reason, breakdown part; `ApplicabilityOverride.tsx` modelled on `CheckAcceptance.tsx`. |
| `docs/scoring.md`, `docs/sync-cost.md`, `docs/operator-guide.md`, `docs/agent-mcp.md`, README § check catalog / `.hangar.json`, `docs/release/ledger.toml` | Explain scores, costs, claims. | Updated (FR-029). |

## Constitution Check

*Pre-research and post-design: PASS (no Complexity Tracking entries).*

| Principle | Gate | Status |
|---|---|---|
| I Provider-agnostic | Facts are neutral words in `domain`; only adapters read platform data; no `if provider ==`; overrides connection-scoped by the repo row's composite key; same-named repos test | PASS |
| II Human-triggered, PR-first | Overrides are operator-only (not on agent/MCP API), previewed, attributed, recorded; sync never writes them; no remediation is triggered; not-applicable checks offer no action | PASS |
| III Fail closed | New endpoints sit behind the existing operator boundary; no new env var; reason/size validated at the boundary | PASS |
| IV Checks are data | `applies_when` is catalog data; the fact vocabulary is a single-sourced map; no UI branch per check | PASS |
| V Homelab simplicity | Two JSON columns, no new table/service/dependency | PASS |
| VI Resilience & rate limits | 0 new requests (locked counts unchanged); 304 carry-forward from the stored snapshot; single-pass read paths; per-repo isolation unchanged | PASS |
| VII Typed contracts & DRY | OpenAPI + `gen:api`; labels from the API; one determination/breakdown function; shared impact helper | PASS |
| VIII Honest state | Not-applicable never a pass; undetermined never "no" and never excluded; legacy snapshots `awaiting_evaluation`; vacuous passes removed; evidence on every decision | PASS |

## Design

1. **Domain** (`domain/models.py`): `RepoTrait`, `TRAITS`, `TraitObservation`, `ApplicabilityRule`,
   `ApplicabilityDecision`/`Source`, `Applicability`, `ApplicabilityOverride`; enum members;
   `Check.applies_when`; `Repo.traits`, `Repo.applicability_overrides`; `ScoreBreakdown` fields.
2. **Rules** (`domain/checks/*.py`): the seven `applies_when` entries (data-model.md table). A
   unit test pins the exact set so an accidental rule on another check fails by name.
3. **Applicability** (`domain/applicability.py`, new, pure): `decide(repo, check) -> Applicability`
   (override → rule any-of → universal; legacy `traits is None` → undetermined/awaiting), evidence
   text built from `TRAITS` + the observation's evidence.
4. **Policy** (`domain/policy.py`): `determination` per R5; `CheckOutcome`; `breakdown_from` per R6;
   `score_breakdown` passes ids; `evidence_for` handles `not_applicable` (rule + fact evidence, or the
   override's reason) and `applicability_undetermined`; `awaiting_evaluation` also when
   `traits is None`.
5. **Adapters**: GitHub and Gitea `interrogate_repo` build `traits` from data in hand (R3 table):
   - tree index lookups for `Dockerfile`, `package.json`, `pyproject.toml`, `Cargo.toml`; workflows
     from `TreeIndex.workflows` or the existing workflow listing; `None` lookups fall back only to
     reads `_files_group` already performs (a state-returning variant of the existing `Dockerfile`
     read; a non-probing `_Files.known_presence` for manifests — `exists()` would probe), else
     undetermined;
   - `releases/latest` result (dict → yes, `_NOT_FOUND` → no, else undetermined);
   - GitHub repo body `owner.type`; on a 304, carry `previous.traits[org_owned]`;
   - no file grant → file-based facts undetermined (`missing_permission`).
   `OBSERVATIONS` text for the seven checks states the rule instead of "→ pass". Demo seed sets
   traits on every seeded repo.
6. **Persistence**: `RepoRow.traits`, `.applicability_overrides` + `to_domain`; sync upsert writes
   `traits` (never overrides); `repositories.set_applicability_overrides(...)` mirrors
   `set_repo_acceptance`; migration per R9.
7. **Services/API**: `services/applicability_overrides.py` (validate → impact → apply/clear → events,
   reusing the impact helper extracted from `catalog_acceptance`); `api/applicability.py` router
   (4 endpoints, `actor_dep`, `session_dep`) included in `api/__init__.py`; `repo_detail`
   (`applicability`, `traits`), `scorecard` (cells/counts), `api/catalog.py` (rule, counts),
   `fleet_remediation` (exclusion + outcome), `api/repos.py` (409), `agent_findings`
   (`not_applicable` map + guidance), `agent_fix_pr` (refuse `not_fixable`), `verification` &
   `remediation_reconcile` (verdict/status map; copy stored overrides onto fresh snapshots).
8. **Contract**: openapi.yaml per contracts/api-applicability.md; `npm run gen:api`.
9. **Frontend**: `status.ts` (glyph, label, tone, reason label, tooltip part); `RepoDetail.tsx`
   (n/a rows, source chip, *Applicability* action, *Repository facts* panel);
   `ScorecardMatrix.tsx`; `Catalog.tsx` (*Applies to*, counts, *Overrides…*);
   `components/ApplicabilityOverride.tsx` (single- and multi-repo, reason required, impact preview,
   confirm, clear); `api.ts` client calls.
10. **Docs/ledger/rehearsal**: scoring.md § Applicability; checks.md regenerated with *Applies to*;
    sync-cost.md (0 new requests; two tree paths); operator-guide.md (overrides); agent-mcp.md
    (`not_applicable`); README (catalog section sentence + `.hangar.json` contrast; no new `##`
    section, so the ledger's README-section classification test is unaffected); CHANGELOG;
    ledger claim `CHECK-APPLICABILITY` + touched claims (R11); operator rehearsal (R12).

## Request-cost impact (FR-005)

**Zero new provider requests** in every measured shape, on both providers (R3). Two names
(`package.json`, `pyproject.toml`) join the tree index's tracked set — filtered in memory from the
one tree already read; no blob is read for any fact. In the head-less shape no probe is added
(`package_manifest` is undetermined unless the root listing settles it). Proven by leaving the
locked numbers in `test_request_measurement.py` / `test_sync_request_budget.py` untouched.
`docs/sync-cost.md` records this.

## Tests (Constitution VII required suites touched: check evaluation, cross-connection isolation, 304 path)

| Test | Covers |
|---|---|
| `backend/tests/unit/test_applicability.py` (new) | `decide` any-of/undetermined/legacy/override; exact v1 rule set; `TRAITS` covers every `RepoTrait` |
| `backend/tests/unit/test_determinations.py` (+) | precedence (suppressed > override > derived > overlay); undetermined keeps detector unknown reason; never a pass; `none_applicable`; breakdown math & ids |
| `backend/tests/unit/test_check_eval.py` (+) | evidence strings; preview split |
| `backend/tests/integration/test_check_applicability.py` (new) | GitHub + Gitea through `SyncService`: docs-only repo, Dockerfile added later, truncated tree + forbidden read, no file grant, forbidden release read, repo-body 304 carry-forward, empty repo, user- vs org-owned; SC-003 "a withheld grant never raises a score" |
| `backend/tests/integration/test_applicability_overrides.py` (new) | 4 endpoints: preview == result; reason/size/`no_rule`/unknown check/repo errors; events per repo; clear; same-named repos on two connections; rename keeps override; repo removal drops it; sync never writes it; not on agent API |
| `backend/tests/integration/test_explainable_scores.py` (+), `frontend/tests/fixtures/explainable_scores.api.json` | three surfaces agree with not-applicable checks in the fixture (SC-002) |
| `test_request_measurement.py`, `test_sync_request_budget.py`, `test_tree_reads.py` | unchanged locked counts (SC-004); tracked paths |
| `test_bulk_remediation.py`, `test_bulk_execution.py`, `test_remediation_pr_first.py`, `test_agent_findings.py`, `test_agent_verify.py`, `test_verified_remediation.py` (+) | exclusion/outcome, 409, agent status & guidance, verdict mapping |
| `test_upgrade_from_release.py`, `test_container_migrations.py` (+) | legacy rows `awaiting_evaluation`; announcement event only on existing installs; downgrade |
| `test_check_inventory.py`, `test_operator_rehearsal.py`, `test_release_ledger.py` | generated docs, rehearsal reconciliation, ledger |
| `frontend/tests/unit/applicability.test.tsx` (new), `status.test.ts`, `explainable-scores.test.tsx`, `catalog-preview.test.tsx` (+) | n/a rendering, facts panel, override dialog (reason required, preview, multi-repo), glyph, tooltip |

## Project Structure

### Documentation (this feature)

```text
specs/018-check-applicability/
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/api-applicability.md
├── checklists/requirements.md
└── tasks.md
```

### Source Code (repository root)

```text
backend/src/hangar/
├── domain/models.py, policy.py, applicability.py (new), checks/{supply_chain,release,security}.py
├── providers/github/detection.py, providers/gitea/detection.py, providers/inventory.py
├── persistence/models.py, repositories.py, seed.py
├── migrations/versions/<rev>_check_applicability.py (new)
├── services/applicability_overrides.py (new), repo_detail.py, scorecard.py, catalog_acceptance.py,
│   fleet_remediation.py, agent_findings.py, agent_fix_pr.py, verification.py, remediation_reconcile.py, sync.py
└── api/applicability.py (new), api/__init__.py, catalog.py, repos.py
backend/tests/{unit,integration}/…  (see Tests)
frontend/src/{lib/status.ts, lib/api.ts, lib/api-types.ts (generated), screens/{RepoDetail,Scorecard,Catalog}.tsx,
              components/{ScorecardMatrix.tsx, ApplicabilityOverride.tsx (new)}}
specs/001-fleet-control-plane/contracts/openapi.yaml
scripts/check_inventory.py, scripts/release/operator_rehearsal.py
docs/{scoring,checks,sync-cost,operator-guide,agent-mcp}.md, docs/release/{ledger.toml,LEDGER.md}, README.md, CHANGELOG.md
```

**Structure Decision**: the existing web-service + SPA layout; one new pure domain module, one
service, one router, one component.

## Open questions (for the owner; defaults chosen so implementation is not blocked)

> **Decided 2026-12-22:** the owner accepted every default below as written.

1. **Release-related checks beyond the two in v1** — should `changelog`, `release_please` and `sbom`
   also apply only to repositories that publish releases? Default: **no** (kept universal; they are
   recommendations to *start* a release practice, and SBOMs also serve deployed services).
2. **Dependency-related checks** — should `dependabot_updates`, `cooldown`, `dep_review` apply only to
   repositories with a package manifest or CI workflows? Default: **no** in v1 (candidate for v2).
3. **`.hangar.json` applicability block** — should repository maintainers also be able to commit
   *applies / does not apply* decisions in-repo? Default: deferred; operator overrides only.
4. **`ci_workflow_green` on a repo with no workflows** — it is `unknown/undeterminable` today though
   its definition calls "not configured" a fail. A detection fix, not applicability; to be filed as
   an issue by the implementer.

## Complexity Tracking

None.
