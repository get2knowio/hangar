# Data model: Check applicability (spec 018)

## Domain (`backend/src/hangar/domain/models.py`) — provider-neutral

### `RepoTrait` (StrEnum, new)

| Member | Label (single-sourced in `TRAITS`) | Meaning |
|---|---|---|
| `has_dockerfile` | Has a Dockerfile | A `Dockerfile` at the repository root at the observed revision |
| `has_workflows` | Has CI workflows | At least one workflow file in the provider's workflow directory(ies) |
| `publishes_releases` | Publishes releases | The provider reports at least one published release |
| `package_manifest` | Has a package manifest | A root `package.json`, `pyproject.toml` or `Cargo.toml` (ecosystems whose lockfile Hangar recognises); `go.mod`, `Gemfile`, `composer.json`, `Pipfile` added by #274 |
| `org_owned` | Owned by an organization | The repository's owner is an organization, not a user account |

`TRAITS: dict[RepoTrait, TraitInfo]`, `TraitInfo(label: str, description: str)` — the one place
these words live; the API sends them, the frontend renders them.

### `TraitObservation` (BaseModel, new)

| Field | Type | Notes |
|---|---|---|
| `value` | `bool \| None` | `None` = undetermined. Never `False` from a refused/failed/truncated read. |
| `evidence` | `str` | What was read, e.g. "No `Dockerfile` in the tree at abc1234", "Owner type: User". |
| `reason` | `UnknownReason \| None` | Set iff `value is None` (`missing_permission` / `undeterminable` / `unavailable`). |

### `ApplicabilityRule` (BaseModel, new) — part of `Check`

| Field | Type | Notes |
|---|---|---|
| `any_of` | `list[RepoTrait]` (non-empty) | The check applies when any named fact is true. |
| `description` | `str` | Plain-language "Applies to …", shown on the catalog and Repo Detail. |

`Check.applies_when: ApplicabilityRule | None = None` — `None` = applies to every repository.

v1 data (in `domain/checks/*.py`):

| Check | `any_of` | `description` |
|---|---|---|
| `pinned_deps` | `[has_dockerfile]` | Repositories with a Dockerfile at the root |
| `actions_pinned_sha` | `[has_workflows]` | Repositories with CI workflows |
| `dangerous_workflow` | `[has_workflows]` | Repositories with CI workflows |
| `release_health` | `[publishes_releases]` | Repositories that publish releases |
| `signed_releases` | `[publishes_releases]` | Repositories that publish releases |
| `lockfile` | `[package_manifest]` | Repositories with a package.json, pyproject.toml, Cargo.toml, go.mod, Gemfile, composer.json or Pipfile (the last four by #274) |
| `two_fa` | `[org_owned]` | Repositories owned by an organization |

### `ApplicabilityDecision` / `ApplicabilitySource` (StrEnums, new)

- `ApplicabilityDecision`: `applies`, `not_applicable`, `undetermined`.
- `ApplicabilitySource`: `universal` (no rule), `derived`, `operator`.

### `Applicability` (frozen dataclass/BaseModel, computed — never stored)

`decision`, `source`, `evidence: str`, `reason: UnknownReason | None` (for `undetermined`),
`traits: list[RepoTrait]` (the rule's facts), `override: ApplicabilityOverride | None`.

### `ApplicabilityOverride` (BaseModel, new)

| Field | Type | Notes |
|---|---|---|
| `decision` | `Literal["applies", "not_applicable"]` | |
| `reason` | `str` | Required, stripped, 1–500 chars. |
| `by` | `str` | Actor (proxy identity / `HANGAR_OPERATOR`). |
| `at` | `datetime` | UTC. |

### Changed enums

| Enum | Added member |
|---|---|
| `Determination` | `not_applicable` |
| `FindingStatus` | `not_applicable` (`status_for(not_applicable)`) |
| `UnknownReason` | `applicability_undetermined`, `override_without_subject` (an *applies* override where the facts say the subject is absent: no pass is shown) |
| `UnmeasuredReason` | `none_applicable` (denominator 0 because of not-applicable checks) |
| `ExclusionReason` (bulk, plan time) | `not_applicable` |
| `BulkOutcome` (bulk, execution revalidation) | `not_applicable` |
| `VerificationStatus` / `CheckVerdict` | `not_applicable` |

### `Repo` (changed)

| Field | Type | Written by |
|---|---|---|
| `traits` | `dict[RepoTrait, TraitObservation] \| None` | adapters, every full observation; `None` = legacy snapshot |
| `applicability_overrides` | `dict[str, ApplicabilityOverride]` | override endpoints only (never sync) |

### `ScoreBreakdown` (changed)

| Field | Type | Meaning |
|---|---|---|
| `not_applicable` | `int` | Scored-set checks excluded as not applicable |
| `not_applicable_ids` | `list[str]` | Their ids, catalog order |
| `applicability_overrides` | `list[str]` | Ids whose applicability was decided by an operator override |
| `preview_not_applicable` | `int` | Preview checks that do not apply (in neither `preview` nor `preview_fail`) |

`denominator = enabled − suppressed − not_applicable`.

## Persistence (`backend/src/hangar/persistence/models.py`, `RepoRow`)

| Column | Type | Notes |
|---|---|---|
| `traits` | JSON, nullable | `{trait: {"value": bool\|null, "evidence": str, "reason": str\|null}}`; NULL = recorded before spec 018. Replaced by `sync.py` on every observation; unknown trait keys / reason values are dropped on read. |
| `applicability_overrides` | JSON, nullable | `{check_id: {"decision", "reason", "by", "at"}}`; NULL = none. Unknown check ids are kept in storage but ignored on read (a catalog removal must not 500). |

`score_set_events` (existing, #263): no schema change; new annotations (research R8, R9).

## Migration

`backend/src/hangar/migrations/versions/<rev>_check_applicability.py`, `down_revision =
"e7f1a3c5b9d2"`: add both columns (no backfill); insert the upgrade announcement event iff
`SELECT count(*) FROM policy > 0`. Downgrade drops both columns and deletes that event.

## State transitions

```
fact derivation (each sync)          override (operator only)
   yes ─┐                              set(applies|not_applicable, reason) ──► stored
   no  ─┼─► rule ─► decision            clear ──────────────────────────────► removed
   undetermined ┘                       (each writes one score_set_event per repo)

determination(repo, check):
 suppressed? ─► suppressed
 override?   ─► applies | not_applicable
 rule?       ─► applies | not_applicable | undetermined
 not_applicable ─► Determination.not_applicable
 undetermined   ─► unknown (detector's reason if it reported unknown, else applicability_undetermined)
 applies        ─► overlay → fail → unknown → verified_pass → unknown/not_evaluated  (unchanged)
   └ by an operator override, a would-be verified_pass is withheld when the derived (override-
     free) decision is not_applicable → unknown/override_without_subject, or undetermined →
     unknown/applicability_undetermined (a vacuous pass — Constitution VIII; review finding 1)
```
