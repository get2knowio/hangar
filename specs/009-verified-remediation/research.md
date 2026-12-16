# Research: Verified Remediation

## D1 — Where a pass may come from
**Decision**: Only `policy.determination(repo, check, None)` on a snapshot read by the provider
(i.e. `verified_pass`). The overlay keeps `working`/`pending` (in-flight, never a pass) and
`remediated` only for demo rows (`simulated`).
**Rationale**: Constitution VIII; the ledger's `README-REMEDIATION-VERIFIED` is contradicted
precisely because `fixed` counted as passing.
**Alternatives**: keep `fixed` and re-check on next sync — rejected: the click still decides
until the next poll, and sync does not reconcile remediation rows.

## D2 — States
`working`, `pr_open`, `deep_link` (existing); `fixed` (demo simulation only); new `merged`,
`pr_closed`, `applied`, `verified`. Only `working`, `pr_open` and (demo) `fixed` overlay.

## D3 — Merge evidence vs verification
Separate nullable columns: `pr_state`, `merged_at`, `merge_commit_sha`, `pr_checked_at`,
`reconcile_error` vs `verification`, `verified_at`, `verified_revision`. A verified state
requires both. Settings use `applied_at` + `readback` in place of merge evidence.

## D4 — Fresh evaluation reuse
Extract `fresh_read(session, connection, conn_row, repo_row)` from `run_verification` into
`services/verification.py` and use it from both. Reuse the cached snapshot when
`last_evaluated_at > evidence time` and `observed_revision` is set — the poller already read
after the merge, so a second read costs quota and proves nothing more.

## D5 — Legacy merge endpoint
Alias to reconcile. A removed endpoint would 404 an old tab; a still-local one would lie.

## D6 — Preview and consent binding
Adapters gain `plan_correction(connection, request) -> CorrectionPlan`, reading the current
file at the default-branch head (two reads: ref + content). `plan_digest` = SHA-256 over
kind, path, base revision, proposed content and settings. Apply with a digest recomputes the
plan and compares; mismatch → 409 `plan_changed`. Digest optional for bulk.

## D7 — Branch reuse that preserves edits
1. Open PR with head `hangar/<check>` → reuse (idempotent hit).
2. Branch exists: compare `base...branch`; `ahead_by > 0` → reuse it; write the file only
   when absent on the branch; open a PR. `ahead_by == 0` → spent; use
   `hangar/<check>-<base sha[:7]>` (deterministic per base, so retries converge).
3. Branch absent: create it from the base SHA, write the file (with the blob SHA when it
   exists, e.g. the cooldown edit), open the PR.
No call updates or deletes a ref.

## D8 — Content (#203)
Provider-neutral `providers/remediation_content.py` renders content per check id and target
path, validated by tests with `yaml.safe_load` / `json.loads`. Cooldown edits are textual
(comments preserved): insert `cooldown:\n  default-days: N` after each `- package-ecosystem:`
line at the item's indentation; refuse when no update entry is recognisable. Renovate: JSON
merge of `minimumReleaseAge: "N days"`. No new runtime dependency (PyYAML is transitive only,
used by tests).

## D9 — Settings read-back
GitHub: enable alerts → enable automated security fixes → GET `vulnerability-alerts` (204/404)
and GET `automated-security-fixes` (`enabled`, `paused`). A failing second write still reads
back both. Outcome `partial` when any requested setting reads back off or unknown.

## D10 — Audit
Add nullable `check_id` and `outcome` to `audit_log`; contract `AuditEntry` gains both. Failed
attempts are audited (`failed`) before the error propagates (#203 acceptance).

## Deferred (tracked issue)
- Real-provider proof on a disposable repository with a correct actor (owner accounts).
