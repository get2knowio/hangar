# Contract: Remediation API (spec 009)

The authoritative schema is `specs/001-fleet-control-plane/contracts/openapi.yaml`; this file
summarizes the spec-009 additions.

## `GET /api/v1/repos/{c}/{r}/checks/{check}/remediation-preview`

200 `CorrectionPlan`:

```json
{
  "check_id": "security_md", "kind": "config_pr", "simulated": false,
  "path": "SECURITY.md", "base_branch": "main", "base_revision": "abc123…",
  "branch": "hangar/security_md", "title": "SECURITY.md present (via Hangar)",
  "body": "…", "existing": false, "content": "# Security policy\n…",
  "diff": "--- /dev/null\n+++ b/SECURITY.md\n@@ …",
  "settings": [], "side_effects": ["Opens a pull request …"],
  "deep_link_url": null, "plan_digest": "sha256:…"
}
```

`settings_patch`: `path`/`content`/`diff` null; `settings` = `[{name, label, current, proposed}]`.
`deep_link`/`report`: `deep_link_url` set (deep_link) and no write fields. A read-only
connection returns the deep-link plan. 404 unknown repo/check; 409 refused content edit
(`detail.code = "content_unsafe"`); 502 provider unavailable.

## `POST …/remediate`

Body: `{ "kind": …, "plan_digest"?: "sha256:…" }`. 200 adds:
`outcome`, `readback` (settings), `remediation` (RemediationRecord). 409
`{"detail": {"code": "plan_changed", …}}` when the digest no longer matches. 502 with the
failure audited when the provider write fails.

## `POST …/reconcile` (and legacy `POST …/merge`, same behavior)

200 `ReconcileResult`: `{ "remediation": RemediationRecord, "audit": [AuditEntry],
"determination": Determination }`. 409 when nothing is recorded to reconcile. A provider
outage is a 200 whose remediation carries `reconcile_error` (the attempt itself is recorded).
Demo connections: simulated merge (`state: fixed`, `simulated: true`).

## `RemediationRecord`

`state`, `kind`, `simulated`, `pr_url`, `pr_number`, `branch`,
`merge { state, merged_at, merge_commit_sha, checked_at }|null`,
`verification { status, verified_at, revision }|null`, `readback {name: bool|null}|null`,
`reconcile_error`, `drifted`, `can_reconcile`.

`RepoDetail.check_groups[].checks[]` gains `remediation: RemediationRecord|null`.

## `AuditEntry`

Gains `check_id` and `outcome` (nullable for legacy rows): `pr_opened`, `pr_reused`,
`settings_applied`, `partial`, `failed`, `pr_open`, `pr_merged`, `pr_closed`, `verified`,
`not_verified`, `verification_unavailable`, `provider_unavailable`, `deep_link`, `reported`,
`simulated`.

## Bulk (`POST /checks/{check}/remediate-batch`)

Unchanged, except a live settings result reports `applied` (was `fixed`).

> Superseded by spec 011: the endpoint was removed in favour of planned bulk runs
> (`/checks/{check_id}/bulk-plans`, `/bulk-runs/…`), which reuse this contract's preview,
> `plan_digest` and branch/PR reuse per target.
