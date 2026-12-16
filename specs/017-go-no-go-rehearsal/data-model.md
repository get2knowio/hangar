# Data Model: Go/No-Go Rehearsal

All entities are JSON or TOML documents produced or read by `scripts/release/*.py`. Nothing is
stored in Hangar's database.

## FrozenInputs (`frozen-inputs.json`)

`image`, `digest` (registry digest or null), `image_id`, `release_digest` (bool), `revision`,
`objects` {path → git object id}, `frozen_at`, `platform`. Written by `freeze`, one per leg.

## ComponentReport

Three existing or new shapes, read as-is:

- `journey-report.json` (spec 014): `result`, `image`, `steps[{step, seconds, exit}]`, `failed_step`.
- `rehearsal-report.json` (spec 007): `result`, `image`, `revision`, `platform`,
  `scenarios[{name, result, elapsed_seconds, error?}]`.
- `operator-rehearsal.json` (this spec): `result`, `image`, `platform`, `revision`,
  `steps[{name, result, elapsed_seconds, error?, details}]`.

## StepResult (normalized inside `record`)

`component` (`journey` | `operator` | `recovery`), `platform`, `step`, `outcome`
(`pass` | `fail` | `observed` | `missing`), `seconds`, `error`, `artifact`.

## GoNoGoRecord (`go-no-go-record.json`)

`recommendation`, `reasons[]`, `frozen` {platform → FrozenInputs}, `rehearsal[]` (the ten named
steps × platforms, each with outcome and seconds and the component steps behind it), `steps[]`
(every StepResult), `failures[]`, `unresolved_risks[]` (gating claim id, title, status,
follow_up), `unsupported_promises[]`, `owner_held[]`, `optional_paths`
{`platforms`: [{platform, rehearsed}], `matrix`: [{path, permission, access_mode, database, arch,
classification, rehearsal}]}, `generated_at`.

## DecisionRecord

See contracts/decision-record.md.

## PublicVerification

`result`, `version`, `digest`, `repo`, `checks[{check, ok, observed}]`, `verified_at`.
