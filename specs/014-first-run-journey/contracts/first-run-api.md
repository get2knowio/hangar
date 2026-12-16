# Contract: `GET /api/v1/first-run`

Behind the access boundary like every `/api/v1` route (spec 003). Read-only; no provider call;
no secret in the body. Schema `FirstRun` in `specs/001-fleet-control-plane/contracts/openapi.yaml`.

```json
{
  "demo": {
    "fixture_connections": 3,
    "live_connections": 0,
    "seeding_enabled": true,
    "mixed": false
  },
  "steps": [
    {"id": "protect_access", "state": "todo", "detail": "…", "action": {"kind": "docs", "href": "docs/quickstart.md#protect-access", "label": "…"}},
    {"id": "encryption_key", "state": "done", "detail": "…", "action": null},
    {"id": "connect", "state": "todo", "detail": "…", "action": {"kind": "route", "href": "/providers", "label": "…"}},
    {"id": "first_sync", "state": "attention", "detail": "…", "action": {"kind": "retry_sync", "connection_id": "gh-acme", "label": "Retry sync"}},
    {"id": "review_finding", "state": "todo", "detail": "…", "action": null}
  ],
  "target": {
    "connection_id": "gh-main", "connection_label": "gh:get2knowio",
    "repo_id": "hangar", "check_id": "license", "check_label": "LICENSE present",
    "severity": "high",
    "action": "deep_link | preview | guidance",
    "href": "https://… (deep_link) | /repos/gh-main/hangar#check-license | /catalog#check-license",
    "simulated": true
  },
  "complete": false
}
```

## Fields

- `demo.fixture_connections` / `live_connections`: counts of `is_demo` and non-demo connections.
- `demo.seeding_enabled`: `HANGAR_SEED_DEMO_DATA`.
- `demo.mixed`: both counts > 0.
- `steps[].id`: `protect_access | encryption_key | connect | first_sync | review_finding`, always
  all five, in this order.
- `steps[].state`: `done | todo | waiting | attention`.
  - `protect_access`: `done` iff mode ≠ `disabled`.
  - `encryption_key`: `done` iff `can_store`.
  - `connect`: `done` iff ≥ 1 live connection; `todo` otherwise. `detail` says whether the
    connection is read-only (recommended) or writable; blocked wording when no key.
  - `first_sync`: `done` iff a live connection has a recorded success (`last_sync_at`);
    `attention` iff none succeeded and the latest attempt of some live connection failed (its
    connection id and recorded outcome in `detail`/`action`); `waiting` iff live connections
    exist with no recorded attempt yet — adding a connection does not sync it, so `waiting` offers
    `retry_sync` labelled "Sync now" for the first such connection by label and names the poll
    interval; `todo` iff no live connection.
  - `review_finding`: `done` when a target exists, or when synced with nothing failing
    (`detail` = "No failing checks", `target` null); `todo` before a first sync. In a
    demo-only instance it is computed over the fixtures (`target.simulated = true`).
- `steps[].action`: `null` or `{kind, label, href?, connection_id?}`; `kind` is `docs` (guide
  anchor), `route` (SPA path), `retry_sync` (POST `/api/v1/providers/{connection_id}/sync`) or
  `review` (the target's `href`, labelled by what it opens: "Open in the provider", "Review the
  fix" or "Read the guidance").
- `target.action`: see research Decision 4; `href` for `deep_link` comes from the adapter.
- `complete`: every step `done`.

## Errors

None beyond the access boundary (401/403). An unreadable credential is reported as a state, not
an error.
