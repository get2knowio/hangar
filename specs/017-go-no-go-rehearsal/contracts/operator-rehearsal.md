# Contract: the operator rehearsal

`scripts/release/operator_rehearsal.py --image REF --platform P [--report-dir DIR] [--port N] [--gitea-port N]`

Stdlib Python, Docker required. Creates one private Docker network, one Gitea container
(`gitea/gitea:1.24.6`, SQLite, registration disabled) and one Hangar container, both published on
`127.0.0.1` only, and removes all three at the end. Exit 0 only when every step passes. Writes
`operator-rehearsal.json` and `operator-rehearsal.md` plus both containers' logs.

Hangar runs with `HANGAR_ACCESS_MODE=forward-auth`, `HANGAR_FORWARD_AUTH_ALLOWED_USER=rehearsal-operator`,
a generated `HANGAR_TRUSTED_PROXY_SECRET` (no CIDR), a generated `HANGAR_SECRET_KEY`,
`HANGAR_SEED_DEMO_DATA=false`, `HANGAR_STALE_AFTER_SECONDS=20`, `HANGAR_POLL_INTERVAL_SECONDS=3600`,
`HANGAR_ALLOW_PUBLIC_BIND=true` (the in-container bind; reachability is the loopback publish).

| # | Step | Asserts |
|---|---|---|
| 0 | `setup` | images present (pulled unless local); network, Gitea and Hangar started; Gitea version is 1.24.6; Hangar `/health` ok; fleet provisioned: org `rehearsal-fleet`, repos `api`, `web`, `docs` (auto-initialised on `main`), an operator token (`write:repository`, `read:organization`, `read:user`) and a separate reviewer (admin) identity |
| 1 | `protected-access` | `GET /api/v1/fleet/overview`: no headers → 401/403; identity header without proxy secret → 401/403; wrong secret → 401/403; right secret, other user → 401/403; right secret + allowed user → 200; `/health` (liveness) → 200 unauthenticated; `/api/v1/health` reports `access_mode: forward-auth` |
| 2 | `scoped-sync` | `POST /providers` creates a writable Gitea connection with allowlist `[api, web]`; `GET /providers/{id}/repos` lists all three as available and `[api, web]` as selected; after `POST /providers/{id}/sync` (202) the attempt is `ok`, `listing_complete`, `observed == 2`, and exactly `api` and `web` have snapshots — `docs` has none; `POST /providers/does-not-exist/sync` → 404 |
| 3 | `score-explanation` | for `api`: `score.denominator == enabled − suppressed − not_applicable` (spec 018); `numerator == verified_pass + remediated`; `numerator + fail + unknown + pending + working == denominator`; `sum(unknown_by_reason) == unknown`; counting the scored (`scored: true`) `check_groups` statuses reproduces `verified_pass`, `fail` and `unknown`; every check appears once and the non-suppressed scored ones number `denominator`; preview checks (`scored: false`, issue #263) are listed apart: they number `score.preview`, their fails number `score.preview_fail`, and each check's `policy_state` / `accepted_scope` agrees with whether it is scored and with `score.repo_accepted`; scored checks showing `not_applicable` are exactly `score.not_applicable_ids` (numbering `score.not_applicable`, never counted as passes), preview ones showing it number `score.preview_not_applicable`, and the scored checks whose `applicability.source` is `operator` are exactly `score.applicability_overrides`; `license` fails with evidence text |
| 4 | `stale-data-recovery` | record `last_sync_at` and the `api` score; `docker stop` Gitea; sync → last attempt `failed` with a named reason, `last_sync_at` and the score unchanged (last good snapshot kept, nothing simulated); after the stale window, the connection/`api` freshness report `stale: true`; `docker start` Gitea, sync → attempt `ok`, `last_sync_at` advanced, `api` `stale: false`, no `sync_error` |
| 5 | `reviewed-pr` | preview for (`api`, `license`): `simulated: false`, `kind: config_pr`, `path: LICENSE`, `base_branch: main`, a `plan_digest`; remediate with that digest → `pr_opened`, `simulated: false`; on Gitea the PR's head is the preview's branch, base `main`, and its `LICENSE` content equals the preview's; the default branch head equals the preview's `base_revision` (no push); a second remediate → `idempotent_hit: true`, still one PR on the server |
| 6 | `verified-pass` | reconcile before merge → state `pr_open`, determination still `fail` (a click never verifies); the reviewer merges on Gitea; reconcile → state `verified`, verification `verified_pass` at the merge commit; repo detail: `license` `verified_pass`, score numerator +1 |
| 7 | `audit-review` | `GET /providers/audit` holds, for (`api`, `license`), exactly the outcomes `pr_opened`, `pr_open`, `pr_merged`, `verified` (newest first), each with actor `rehearsal-operator`, the connection label and the PR URL; the idempotent repeat added none; no entry claims a write that did not happen |
| 8 | `artifacts-secret-free` | no generated secret (key, proxy secret, tokens, admin password) in any file under the report directory |

The report: `{result, image, platform, revision, head, run, gitea_version, started_at, finished_at,
steps: [{name, result, elapsed_seconds, error?, details}]}`. Secrets never enter it.

## CI

`.github/workflows/go-no-go.yml`, job `rehearse`, one leg per platform in `deploy/platforms.json`.
