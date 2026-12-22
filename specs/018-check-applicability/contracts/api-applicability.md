# Contract: check applicability (spec 018)

The boundary stays `specs/001-fleet-control-plane/contracts/openapi.yaml`; this file lists the
deltas to make there (then `npm run gen:api`). Everything is additive: no field is removed or
renamed, and existing enum members keep their meaning.

## Enum deltas (`components/schemas`)

| Schema | Add |
|---|---|
| `Determination` | `not_applicable` — the check does not apply to this repository (derived from repository facts or set by an operator override); in neither numerator nor denominator; never a pass |
| `FindingStatus` | `not_applicable` |
| `UnknownReason` | `applicability_undetermined` — whether the check applies could not be determined (the fact it rests on was unreadable); the check stays in the denominator. `override_without_subject` — an operator override says the check applies, but the repository's facts say it has nothing for the check to inspect; no pass is shown (review finding 1) |
| `UnmeasuredReason` | `none_applicable` — every scored check is suppressed or not applicable, at least one not applicable |
| `BulkExclusionReason` | `not_applicable` |
| `BulkOutcome` | `not_applicable` (execution-time revalidation found the check no longer applies) |
| `RemediationRecord.verification.status` enum, `CheckVerdict` | `not_applicable` |
| `ScoreSetEvent.scope` (`AcceptanceScope`) | unchanged — overrides record `repo`, the upgrade announcement `install` |

## New schemas

```yaml
RepoTrait:
  type: string
  enum: [has_dockerfile, has_workflows, publishes_releases, package_manifest, org_owned]
TraitFact:            # one repository fact as observed at the last sync
  type: object
  required: [id, label, description, value, evidence, reason]
  properties:
    id: { $ref: "#/components/schemas/RepoTrait" }
    label: { type: string, example: "Has a Dockerfile" }
    description: { type: string }
    value: { type: boolean, nullable: true, description: "null = could not be determined" }
    evidence: { type: string, example: "No Dockerfile in the tree at abc1234" }
    reason: { allOf: [{ $ref: "#/components/schemas/UnknownReason" }], nullable: true }
ApplicabilityRule:
  type: object
  required: [any_of, description]
  properties:
    any_of: { type: array, minItems: 1, items: { $ref: "#/components/schemas/RepoTrait" } }
    description: { type: string, example: "Repositories with a Dockerfile at the root" }
ApplicabilityOverride:
  type: object
  required: [decision, reason, by, at]
  properties:
    decision: { type: string, enum: [applies, not_applicable] }
    reason: { type: string }
    by: { type: string }
    at: { type: string, format: date-time }
CheckApplicability:   # per (repo, check), computed at read time
  type: object
  required: [decision, source, evidence, reason, rule, override]
  properties:
    decision: { type: string, enum: [applies, not_applicable, undetermined] }
    source: { type: string, enum: [universal, derived, operator] }
    evidence: { type: string }
    reason: { allOf: [{ $ref: "#/components/schemas/UnknownReason" }], nullable: true }
    rule: { allOf: [{ $ref: "#/components/schemas/ApplicabilityRule" }], nullable: true }
    override: { allOf: [{ $ref: "#/components/schemas/ApplicabilityOverride" }], nullable: true }
OverrideRequest:
  type: object
  required: [check_id, decision, reason, repos]
  properties:
    check_id: { type: string }
    decision: { type: string, enum: [applies, not_applicable] }
    reason: { type: string, minLength: 1, maxLength: 500 }
    repos: { type: array, minItems: 1, maxItems: 500, items: { $ref: "#/components/schemas/RepoRef" } }
ClearOverrideRequest:
  type: object
  required: [check_id, repos]
  properties:
    check_id: { type: string }
    repos: { type: array, minItems: 1, maxItems: 500, items: { $ref: "#/components/schemas/RepoRef" } }
OverrideImpact:
  type: object
  required: [check_id, decision, repo_count, affected_count, changed_count, repos, fleet_before, fleet_after]
  properties:
    check_id: { type: string }
    decision: { type: string, enum: [applies, not_applicable, cleared] }
    repo_count: { type: integer }
    affected_count: { type: integer, description: repos whose scored set changes }
    changed_count: { type: integer, description: repos whose score changes }
    repos: { type: array, items: { $ref: "#/components/schemas/RepoImpact" } }
    fleet_before: { $ref: "#/components/schemas/FleetFigure" }
    fleet_after: { $ref: "#/components/schemas/FleetFigure" }
OverrideResult:
  type: object
  required: [impact, events]
  properties:
    impact: { $ref: "#/components/schemas/OverrideImpact" }
    events: { type: array, items: { $ref: "#/components/schemas/ScoreSetEvent" } }
```

## Changed schemas

- `ScoreBreakdown`: add required `not_applicable: integer`, `not_applicable_ids: string[]`,
  `applicability_overrides: string[]`, `preview_not_applicable: integer`; `denominator` description
  becomes `enabled − suppressed − not_applicable`.
- `RepoDetail`: add `traits: TraitFact[]` (every `RepoTrait`, in enum order; `value: null` with
  evidence "Awaiting re-evaluation on the next sync" for a legacy snapshot); each
  `check_groups[].checks[]` item gains `applicability: CheckApplicability`. `pass_count` display
  string appends ` · K not applicable` (display only).
- `CatalogCheck`: add `applies_when: ApplicabilityRule | null`, `not_applicable_count: integer`
  (repos where the check does not apply), `override_count: integer`. `pass_count` never includes a
  not-applicable repo (it never did count one as a pass after this change; asserted).
- Scorecard response: `rows[].cells[]` may be `not_applicable`; `checks[]` and `preview_checks[]`
  gain `not_applicable_count`.
- `AgentFinding`: `status`/`determination` may be `not_applicable`; adds `applicability:
  CheckApplicability`. `fix_plan` for a not-applicable check returns the state guidance "This check
  does not apply to this repository …" with no suggested change (same shape as suppressed); the
  agent fix-PR endpoint refuses with `not_fixable`.

## New endpoints (`tags: [catalog]`)

| Method & path | Body | 200 | Errors |
|---|---|---|---|
| `POST /api/v1/applicability/overrides/preview` | `OverrideRequest` | `OverrideImpact` (changes nothing) | 404 `unknown_check` / `repo_not_found`; 422 blank reason, >500 repos, `no_rule` (`applies` on a check without a rule) |
| `POST /api/v1/applicability/overrides` | `OverrideRequest` | `OverrideResult` (one event per repo whose stored override changed) | same |
| `POST /api/v1/applicability/overrides/clear/preview` | `ClearOverrideRequest` | `OverrideImpact` (`decision: cleared`) | 404 as above |
| `POST /api/v1/applicability/overrides/clear` | `ClearOverrideRequest` | `OverrideResult` | 404 as above; a repo with no override for the check is a no-op (no event) |

All four sit behind the existing operator access boundary (forward-auth / OIDC / disabled), like
`/api/v1/policy/acceptance`. They are NOT exposed on the agent API or MCP (operator-only, Constitution
II). Actor = the request's `actor_dep`.

## Existing endpoints that change behaviour

| Endpoint | Change |
|---|---|
| `POST /repos/{c}/{r}/checks/{id}/remediate`, `GET …/remediation-preview` | 409 `{"detail": {"code": "not_applicable", "message": …}}` when the check's determination is `not_applicable`; nothing written, no audit entry. |
| `POST /checks/{id}/bulk-plans` | Not-applicable repos excluded with `not_applicable`; at execution a target that stopped applying is skipped with outcome `not_applicable`. |
| `GET /policy/history`, Repo Detail `score_history` | Include override and upgrade-announcement events. |
