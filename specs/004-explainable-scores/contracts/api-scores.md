# Contract deltas: `specs/001-fleet-control-plane/contracts/openapi.yaml`

The changes are additive or nullable-widening. Frontend types are regenerated with `npm run gen:api`.

## New component schemas

```yaml
UnknownReason: { type: string, enum: [missing_permission, unavailable, undeterminable, not_evaluated] }
Determination: { type: string, enum: [verified_pass, remediated, pending, working, fail, unknown, suppressed] }
UnmeasuredReason: { type: string, enum: [no_enabled_checks, all_suppressed, nothing_determined, awaiting_evaluation, no_repos, no_measured_repos] }
ScoreBreakdown:
  type: object
  required: [enabled, suppressed, denominator, numerator, verified_pass, remediated, pending, working, fail, unknown, unknown_by_reason, coverage_pct, measured, unmeasured_reason, score_pct, stale]
  properties: (see data-model.md; integers, `coverage_pct`/`score_pct` nullable, `unmeasured_reason` nullable $ref UnmeasuredReason, `unknown_by_reason` object of integers)
CheckObservation:
  type: object
  properties: { provider: string, provider_name: string, observation: string, capability: string|null, fallback: string, evaluated: boolean, best_tier_label: string }
```

## Changed fields

| Location | Change |
|---|---|
| `/fleet/overview` `summary.compliance_pct` | integer → nullable integer |
| `/fleet/overview` `summary` | + `compliance_unmeasured_reason` (nullable UnmeasuredReason), + `measured_repo_count` |
| Overview Compliance stat tile | `value` is `"—"` and `sub` is `"not measured"` when compliance is null |
| `RepoRow.hygiene_pct` | nullable; + `score: ScoreBreakdown` |
| `/fleet/scorecard` `compliance_pct` | nullable; + `compliance_unmeasured_reason`, + `measured_repo_count` |
| Scorecard `rows[].hygiene_pct` | nullable; + `rows[].score: ScoreBreakdown` |
| `RepoDetail.hygiene_pct` | nullable; + `score: ScoreBreakdown`, + `last_evaluated_at` (nullable date-time string) |
| RepoDetail check item | + `determination: Determination`, + `unknown_reason` (nullable UnknownReason) |
| `CatalogCheck` | + `observations: CheckObservation[]` |

`pass_count` (a display string) stays for compatibility. Logic MUST read `score`.

## Evidence strings by determination (display only)

| Determination / reason | Evidence |
|---|---|
| verified_pass | `Check.evidence_pass` or "Detected" (license: the SPDX id) |
| remediated | "Fix recorded by Hangar; awaiting the next provider read to verify" |
| pending | "Correction opened as a pull request" |
| working | "Submitting correction…" |
| fail | `Check.evidence_fail` |
| unknown / missing_permission | "Insufficient scope on this connection" |
| unknown / unavailable | "Not available on this provider" |
| unknown / undeterminable | "Could not be determined from the provider's response" |
| unknown / not_evaluated (snapshot has an evaluated set) | "Not evaluated: no detector on this provider reports this check" |
| unknown / not_evaluated (legacy snapshot) | "Awaiting re-evaluation on the next sync" |
| suppressed | the reason, or "Suppressed by .hangar.json" |
