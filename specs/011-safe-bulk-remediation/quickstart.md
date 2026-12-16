# Quickstart: Safe Bulk Remediation (spec 011)

From `backend/` with the worktree venv on `PATH`, `HANGAR_ACCESS_MODE=disabled` and a Fernet
`HANGAR_SECRET_KEY`:

```bash
pytest tests/integration/test_bulk_mixed_batch.py -q     # the prompt's mixed batch (respx GitHub)
pytest tests/integration/test_bulk_execution.py -q       # bounds, quota, cancel, restart, retry, redaction
pytest tests/integration/test_bulk_remediation.py -q     # demo plan → confirm → counts, API states
```

Manual (demo data, `HANGAR_SEED_DEMO_DATA=true`):

1. Scorecard → click a check's fail count → **Review plan**. Every repo in scope is listed:
   included targets with their PR path/branch/diff or settings, excluded ones with a reason.
2. **Confirm N** → progress with per-state counts; **Cancel run** stops before the next target.
3. **Retry failed** re-runs failed targets only. Recent runs stay listed under the scorecard
   with counts computed from history, including after a restart.

Disable bulk writes (the beta fallback): `HANGAR_BULK_WRITES=false` — plans still preview;
confirm/resume/retry answer 409 `bulk_writes_disabled`; single-repo fixes are unchanged.

Owner verification (real provider): see the follow-up issue linked from the PR.
