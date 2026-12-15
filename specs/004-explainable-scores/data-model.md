# Data Model: Explainable Scores

## Enums (domain/models.py, provider-neutral)

- **UnknownReason**: `missing_permission`, `unavailable`, `undeterminable`, `not_evaluated`.
- **Determination**: `verified_pass`, `remediated`, `pending`, `working`, `fail`, `unknown`, `suppressed`.
  - Mapped to `FindingStatus`: `verified_pass`/`remediated` → `pass`; the others map to the same-named status.
- **UnmeasuredReason**: `no_enabled_checks`, `all_suppressed`, `nothing_determined`, `awaiting_evaluation` (a legacy snapshot with `evaluated` NULL, until its next sync), `no_repos`, `no_measured_repos`. The first four apply to a repo, the last two to a fleet.

## Repo (snapshot), extended

| Field | Type | Notes |
|---|---|---|
| `evaluated` | `list[str] \| None` | Check IDs the detector evaluated in this interrogation. `None` = a legacy row; nothing is treated as evaluated. |
| `unknown_reasons` | `dict[str, UnknownReason]` | One per entry in `unknowns`. A missing entry reads as `undeterminable`. |

Persisted as `repos.evaluated` (JSON, nullable) and `repos.unknown_reasons` (JSON, nullable). Migration `c05e7a1b9d42`.

**Invariants**: `fails ∩ unknowns = ∅` (fail wins, as adapters already do). Every key of `unknown_reasons` is in `unknowns`.

## Check, extended

| Field | Type | Notes |
|---|---|---|
| `evidence_pass` | `str` (default `""`) | Pass evidence as data. Empty means the generic "Detected" (the license SPDX enrichment is kept). |

`dep_review.label` becomes "Dependency review workflow present".

## Determination resolution (`policy.determination`)

Order: suppressed → remediation overlay (`fixed`→`remediated`, `working`, `pr_open`→`pending`) → `fail` → `unknown` (with its reason) → `verified_pass` if the check is in `evaluated` → else `unknown` / `not_evaluated`.

## ScoreBreakdown (per repo)

| Field | Type | Meaning |
|---|---|---|
| `enabled` | int | Checks the policy enables |
| `suppressed` | int | Enabled checks suppressed by `.hangar.json` |
| `denominator` | int | `enabled − suppressed` |
| `verified_pass` | int | |
| `remediated` | int | Counted in the numerator; never a verified pass |
| `pending` | int | |
| `working` | int | |
| `fail` | int | |
| `unknown` | int | Every reason |
| `unknown_by_reason` | `{reason: int}` | Only the reasons that are present |
| `numerator` | int | `verified_pass + remediated` |
| `coverage_pct` | `int \| null` | `round((denominator − unknown) / denominator × 100)`; `null` when the denominator is 0 |
| `measured` | bool | `denominator > 0` and `denominator − unknown > 0` |
| `unmeasured_reason` | `UnmeasuredReason \| null` | |
| `score_pct` | `int \| null` | `round(numerator / denominator × 100)` when measured |
| `stale` | bool | The snapshot is older than `stale_after_seconds` or was never evaluated |

## Fleet score

| Field | Meaning |
|---|---|
| `compliance_pct` | Mean of measured repos' `score_pct`, rounded; `null` if none |
| `compliance_unmeasured_reason` | `no_repos` / `no_measured_repos` / `null` |
| `measured_repo_count` | Repos with `measured = true` |
| `clear_count` | Measured repos with a score of at least 85 |

## CheckObservation (providers/base.py)

| Field | Type | Meaning |
|---|---|---|
| `observation` | str | What the adapter reads (platform wording is fine; it lives in the adapter) |
| `capability` | `Capability \| None` | The grant required to read it |
| `fallback` | str | What is reported when it cannot be read |
| `evaluated` | bool | `False` when the adapter never evaluates it (reason `unavailable` or `not_evaluated`) |

Every adapter table MUST have exactly one entry per `CATALOG` key.
