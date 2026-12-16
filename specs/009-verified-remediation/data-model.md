# Data Model: Verified Remediation

## `remediations` (existing table, extended — all new columns nullable)

| Column | Type | Meaning |
|---|---|---|
| `state` | str | `working` · `pr_open` · `fixed` (demo simulation only) · `merged` · `pr_closed` · `applied` · `verified` |
| `simulated` | bool? | true when the row was produced by the demo simulator |
| `branch` | str? | review branch the PR was opened from |
| `pr_state` | str? | merge evidence: `open` · `merged` · `closed` as the provider last reported |
| `merged_at` | datetime? | provider's merge time |
| `merge_commit_sha` | str? | provider's merge commit |
| `pr_checked_at` | datetime? | when Hangar last read the PR |
| `applied_at` | datetime? | when a settings write was accepted |
| `readback` | JSON? | `{setting: true/false/null}` read back after a settings write |
| `verification` | str? | `verified_pass` · `still_failing` · `unknown` · `suppressed` · `unavailable` |
| `verified_at` | datetime? | `last_evaluated_at` of the snapshot the verification used |
| `verified_revision` | str? | `observed_revision` of that snapshot |
| `reconcile_error` | str? | `provider_unavailable` · `verification_unavailable` · null |
| `updated_at` | datetime? | last change |

Overlay (policy): `working` → working, `pr_open` → pending, `fixed` → remediated **only when the
connection is demo**; every other state → no overlay.

State transitions (live):

```
(none|pr_closed|merged|verified) --remediate config_pr--> pr_open
pr_open --reconcile: provider open--> pr_open
pr_open --reconcile: provider closed unmerged--> pr_closed
pr_open|merged --reconcile: provider merged--> merged --fresh pass--> verified
(none|applied|verified) --remediate settings_patch--> applied --fresh pass--> verified
any --provider down--> unchanged (+ reconcile_error)
```

Demo: `pr_open --merge/reconcile--> fixed (simulated)`; `settings_patch --> fixed (simulated)`.

Migration `c9f0d2e4a6b8` (down `a1d5e7c3f9b2`): add the columns; convert live rows
`state='fixed'` to `merged` (config_pr) or `applied` (settings_patch) — they were never verified;
mark demo rows `simulated=true`. Mirrored on the pre-Alembic reconcile path.

## `audit_log` (extended)

| Column | Type | Meaning |
|---|---|---|
| `check_id` | str? | the check the entry is about |
| `outcome` | str? | structured outcome (see contract) |

## Not stored

`CorrectionPlan` (preview) and `PullRequestStatus` (adapter read) are transient values.
