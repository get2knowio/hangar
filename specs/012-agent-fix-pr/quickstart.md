# Quickstart — agent fix PRs (spec 012)

1. `HANGAR_AGENT_ACCESS=true` and `HANGAR_AGENT_FIX_PR=true`; restart. The access posture now
   warns `agent-fix-pr`.
2. Providers → Agent access: name, one connection, tick "Allow fix PRs", list the repositories,
   expiry ≤ 30 days. Copy the token.
3. In the agent: `hangar_resolve_repo` → `hangar_list_findings` → `hangar_get_fix_plan` on a
   failing content check. Read `diff_preview`; if acceptable, `hangar_open_fix_pr` with the
   returned `plan_id` within 15 minutes.
4. A maintainer reviews and merges the PR; then `hangar_verify_fix`.

Hermetic proof: `pytest tests/integration/test_agent_fix_pr.py`.
