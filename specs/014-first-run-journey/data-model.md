# Data Model: First-Run Journey (spec 014)

No persisted entity is added and no migration is needed. Everything below is derived per request
from rows that already exist (connections, repo snapshots, policy, remediation overlay) and from
settings.

## FirstRun (response of `GET /api/v1/first-run`)

| Field | Type | Source |
|---|---|---|
| `demo` | DemoSummary | connection rows' `is_demo`; `Settings.seed_demo_data` |
| `steps` | list[FirstRunStep] (always 5, fixed order) | see below |
| `target` | ReviewTarget \| null | `load_fleet("all")` + `determination` + `Check.tier_for` |
| `complete` | bool | all steps `done` |

## DemoSummary

`fixture_connections:int`, `live_connections:int`, `seeding_enabled:bool`, `mixed:bool`.

## FirstRunStep

`id: StepId`, `state: StepState`, `detail: str`, `action: StepAction | null`.

- `StepId` = `protect_access | encryption_key | connect | first_sync | review_finding`
- `StepState` = `done | todo | waiting | attention`
- State transitions (per step, driven only by recorded facts):
  - `connect`: todo → done (first live connection stored)
  - `first_sync`: todo → waiting (connection stored, no attempt) → attention (attempt failed,
    no success yet) → done (a success recorded); attention → done on a later success
  - `review_finding`: todo → done (target found, or synced and clear)

## StepAction

`kind: docs | route | retry_sync | review`, `label: str`, `href: str | null` (repo-relative
`docs/…#anchor` for `docs`, SPA path for `route`/`review` when internal, absolute provider URL
for a `deep_link` review), `connection_id: str | null` (for `retry_sync`).

## ReviewTarget

`connection_id`, `connection_label`, `repo_id`, `check_id`, `check_label`,
`severity: low|medium|high`, `action: deep_link | preview | guidance`, `href`, `simulated: bool`.

Selection key (deterministic): severity desc → connection label → repo id → catalog order.
Eligibility: enabled in policy, not suppressed, determination `fail`, connection is live with
credential status `ok` (or, in a demo-only instance, a fixture connection).
