# Research: Beta Release Qualification Plan & Evidence Ledger

All observations dated 2026-12-15, at main `5ebdb6492a7ac2906151cfc2458889e05f2990de`.

## Decisions

### R1 — Ledger source format: TOML
- **Decision**: `docs/release/ledger.toml`, read with the standard library's `tomllib`.
- **Rationale**: Python ≥3.12 is already required, and `tomllib` ships with it, so no dependency is needed. TOML arrays of tables (`[[claim]]`, `[[claim.evidence]]`) are easy to hand-edit and diff, multi-line strings fit the "repeatable steps" field, and native dates make dated evidence type-checked.
- **Alternatives**:
  - JSON: noisy to hand-edit, no comments, no dates.
  - YAML: would add a PyYAML dependency (Principle V), and its implicit typing is a hazard.
  - A Markdown table as the source: cannot be validated reliably.
  - A database or Notion: not versioned with the code it qualifies.

### R2 — Human view: generated Markdown, drift-checked
- **Decision**: Generate `docs/release/LEDGER.md` from the TOML. Rule L017 and the test fail when the committed file differs from `render` output.
- **Rationale**: FR-016 asks for a single readable page, and Clarifications Q2 asks for one source of truth. This is the same pattern the repo already uses for `api-types.ts` ← OpenAPI.
- **Alternatives**: hand-maintained Markdown, which drifts (the README catalog count already shows this); or rendering only in CI, which would leave nothing to read without running a tool.

### R3 — Where the consistency check runs: the existing backend pytest job
- **Decision**: `backend/tests/unit/test_release_ledger.py` loads `scripts/release_ledger.py` by path and asserts that the real ledger passes, the view is in sync, and each rule rejects a broken fixture.
- **Rationale**: FR-015 requires the check in the normal test run. CI's `Backend` job already runs `pytest` on every PR, which avoids a new workflow or job (Principle V) and makes the check a required status for free.
- **Alternatives**: a new CI job, which is another moving part and not required by branch protection without extra configuration; or a pre-commit hook, which can be bypassed and has no hook framework in the repo.

### R4 — Support matrix lives inside the ledger
- **Decision**: Store `[[matrix]]` rows in `ledger.toml` and render them as a section of `LEDGER.md`.
- **Rationale**: Matrix rows reference claim ids (Clarifications Q5), and keeping both in one file lets L010/L011 enforce referential integrity without cross-file loading.
- **Alternatives**: a separate `support-matrix.toml`, which is more files for no gain at this scale.

### R5 — Evidence classes: add `inspection` alongside the three runtime classes
- **Decision**: Evidence items use `mocked`, `packaged`, `real-provider` or `inspection`. Existing-test pointers use only the first three.
- **Rationale**: The spec's three classes describe *runs*. Much of this spec's own evidence comes from reading code, docs and public registry metadata (the registry tag mismatch, the README count). Labelling that "mocked" would be dishonest (Principle VIII), so it gets an explicit class. `inspection` can support `contradicted` and `failed` statuses, and it can support `verified` only for claims that are themselves about artifacts or docs (for example "image is multi-arch" by manifest inspection). Runtime behavior claims still need a run.
- **Alternatives**: forcing every observation into the three runtime classes, which misrepresents evidence.

### R6 — Script placement and typing
- **Decision**: Place the script at the repo root as `scripts/release_ledger.py`. Make it importable, with full type annotations. It gets ruff-linted through the test import path and is also run explicitly with `ruff check ../scripts`. mypy stays scoped to `hangar`.
- **Rationale**: Release tooling qualifies the product rather than being part of it. Keeping it out of `backend/src/hangar` keeps it out of the image and out of the product's import graph. Widening mypy's `packages` would change a CI gate this spec does not own (and #152 rewrites gates).
- **Alternatives**: `backend/src/hangar/release/` was rejected because it would ship in the product image. `docs/release/ledger.py` was rejected because docs should not hold executable code.

### R7 — Candidate comparison uses anonymous public endpoints only
- **Decision**: `compare` uses `api.github.com` REST (latest release, commits, compare) and an anonymous GHCR bearer token for manifest HEAD/GET. It never reads `GITHUB_TOKEN`.
- **Rationale**: SC-006 requires a second person to reproduce the comparison with no credentials. The anonymous GitHub rate limit (60 requests/hour) easily covers the 4 calls. The manifest index digest is what `docker pull <tag>` resolves, and the per-platform entries show multi-arch coverage. Attestation entries (`unknown/unknown`) are excluded from the platform list.
- **Alternatives**: `git ls-remote` for tags, which gives tag objects but not release status or `ahead_by`; or `docker manifest inspect` / `crane`, which add a tool dependency.

### R8 — Owner and roles
- **Decision**: `owner = "@pofallon"` (CODEOWNERS) on every claim. A separate `role` field carries the decision-checklist role (release, operator, product, security, launch) from the readiness review.
- **Rationale**: Single-maintainer project. The roles keep the five sign-offs distinct even while one person holds them (spec Assumptions).

## Observed facts used to populate the ledger

### Candidate comparison (anonymous, 2026-12-15)
| Item | Value |
|---|---|
| Latest release | `v0.3.11`, published 2026-07-07T15:15:21Z. Releases v0.3.7–v0.3.11 were all published between 15:15:09 and 15:15:21 |
| Release commit | `281f15e…` (`chore(release): 0.3.11 (#57)`) |
| main | `5ebdb6492a7ac2906151cfc2458889e05f2990de`, 55 commits ahead of v0.3.11 |
| `0.3.11` | `sha256:fd57a43e07e796d204d5b181ac712f8260f8ebbe464522b5a62708dc512c9c77`, linux/amd64 + linux/arm64 |
| `latest`, `0.3`, `0` | `sha256:44449ec0e63c735d335c631ea7d729849dcf334185af5900998d1eacb7910cfc`, **equal to `0.3.6`**, not 0.3.11 |
| Cause (inferred, to confirm in spec 08) | `release.yml` triggers on both `push: tags` and `release: published`, and the five release runs raced. Moving tags went to whichever run finished last. The workflow's `concurrency:` group is per-ref (`release-${{ github.ref }}`), so it never serializes runs across versions. |

### Artifact contradictions
- README "31 checks" (two places) vs `len(CATALOG) == 32` in `backend/src/hangar/domain/checks/__init__.py`.
- README: Gitea "designed-for" (intro) vs "a first-class provider" (§ Providers). A Gitea adapter exists and is registered (`backend/src/hangar/providers/registry.py`).
- README quickstart: "no source checkout" vs `docker compose -f deploy/docker-compose.example.yml`, a path that only exists in a checkout.
- `deploy/docker-compose.example.yml` forwards 14 `HANGAR_*` settings into the container. `deploy/.env.example` documents settings it does not forward, including `HANGAR_OIDC_ALLOWED_USERS`, `HANGAR_OIDC_ALLOWED_GROUPS` and `HANGAR_FORWARD_AUTH_ALLOWED_USER`.
- README § License says "See repository for license details", which neither names the license nor links it.

### Pending changes
- PR #152 "chore: adopt the portfolio Python project standard": open, mergeable, head `a145d2f…`. It would change versioning (hatch-vcs), CI gates (mise, format check, coverage floor 89, a matrix covering Python 3.12 and 3.14), release behavior (a test gate, a GitHub Release, fixed prerelease detection), and `requires-python <3.15`.
- 30 open Dependabot PRs (#147–#201), including the Python 3.15 base image (#201), authlib 1.9.1 (#198) and cryptography 50.0.1 (#154).
- Open issues: #110 (dependency-graph check), #62 (manual policy remediation for settings/org-level checks).

## Claim inventory findings

A read-only code sweep (2026-12-15, at `c533367`) produced the per-claim map below. Four of its findings were spot-verified directly in code before use: the `effective_status` default of pass, the placeholder PR body, discovery without pagination, and `mark_merged` with no provider read.

### Evidence-class facts (apply to every claim)
- **Every backend test is in-process and mocked.** They run under FastAPI `TestClient` on a temp SQLite file with `HANGAR_SEED_DEMO_DATA=true`. A credential-less connection routes to `DemoProvider`, and provider HTTP is faked with `respx` or monkeypatched clients.
- **No test is `packaged`.** Nothing builds or runs the image. `test_container_migrations.py` calls `apply_migrations()` in-process.
- **No test is `real-provider`.**
- **Playwright e2e** runs against the Vite dev server plus a seeded backend (mocked), and **CI does not run it**.
- **CI** runs on x86_64 only. No Postgres service, no arm64 execution, and no image build in CI.
- **`release.yml`** pushes images with **no test gate**.

### Claim map (implementation · tests · missing proof · contradictions)
| Claim | Implementation | Existing tests (all mocked) | Contradictions observed |
|---|---|---|---|
| SC-001 overview <5s @500 | `api/fleet.py`, `services/overview.py`, `screens/Overview.tsx` | `test_overview_perf.py` (500 rows inserted into one connection, times the JSON API only) | Discovery is unpaginated: GitHub `per_page=100` (`github/adapter.py:258-268`), Gitea `limit=50`, so one connection never exceeds 100/50 repos |
| SC-002 one figure, every fail has a path | `services/overview.py`, `domain/policy.py`, `RemediationControl.tsx` | `test_check_eval.py`, `test_review_fixes.py`, `test_remediation_readonly.py`, `remediation-control.test.tsx` | `unknown` lowers the figure; "Report" is a note, not an action |
| SC-003 new repo within one cycle | `services/sync.py:118-180` | none end-to-end (sync is faked in tests); discovery respx only | Discovery cap; allowlisted connections never add new repos |
| SC-004 second connection by config | `api/providers.py`, `services/connections.py`, `ConnectionModals.tsx` | `test_multi_connection.py`, `test_credential_reuse.py`, `test_github_app_flow.py` | Connections are added in-app and stored in the DB, but `.env.example` says "no in-app config UI"; slug-from-label ids may collide |
| SC-005 a check is data | `domain/checks/*`, `api/catalog.py` | `test_check_eval.py`, `test_catalog_doc_urls.py`, `scorecard.spec.ts` | Detection lives in adapters; `effective_status` **defaults to pass** for any check an adapter never reports, so a data-only check fabricates a pass |
| SC-006 stand up from README alone | README, CONTRIBUTING, `deploy/` | none | README defers to CONTRIBUTING; example compose says "the table in README.md" (absent); quickstart needs a checkout |
| SC-007 fail-closed start; forged header denied | `config.py:291-305`, `auth/forward_auth.py` | `test_auth_mode.py`, `test_auth_header_trust.py`, `test_security_fixes.py` (function-level, TestClient) | Error text names only the legacy `HANGAR_FORWARD_AUTH`; quickstart defaults to `disabled`; default trusted CIDR `172.16.0.0/12` likely includes the docker bridge gateway (inferred); public-bind gate reads `settings.host`, but the container binds 0.0.0.0 |
| SC-008 PR-only, audited, idempotent | `domain/remediation.py`, `github/adapter.py:322-407`, gitea `_open_pr`, `services/audit.py` | `test_remediation_pr_first.py`, `test_remediation_idempotency.py`, `test_bulk_remediation.py`, `test_gitea_remediation.py` | **PR content is placeholder markdown** written to LICENSE, SECURITY.md, dependabot.yml, release-please/renovate JSON (invalid configs); cooldown "passes" by substring match; Gitea contributing PR writes a non-detected path; failed corrections are not audited |
| SC-009 outage → last good snapshot | `services/sync.py`, `api/system.py`, `Topbar.tsx` | `test_sync_backoff.py`, `test_manual_refresh.py`, `test_honest_state.py` | `last_sync_at` bumps even when every interrogation fails; Topbar shows the newest sync across connections; ETags are memory-only |
| SC-010 no read-path provider bursts | read APIs use the store; `github/adapter.py:205-250` ETag | `test_provider_resilience.py`, `test_github_live.py` ETag tests | Only `/repos/{o}/{r}` is conditional (about 18 other GETs per repo per cycle are not); repo-picker GET is live; no call-count or quota test |
| README multi-arch image | `release.yml` (QEMU amd64+arm64) | none | `latest`/`0.3`/`0` = 0.3.6; double trigger plus race; base images not digest-pinned; FastAPI reports `version="0.1.0"` |
| README quickstart | `deploy/docker-compose.example.yml` | none | Needs a checkout; `.env.example` sets `HANGAR_FORWARD_AUTH=enabled`, which is not forwarded |
| README ETag / no-quota | as SC-010 | `test_github_live.py` (respx) | "Unchanged poll costs no quota" is false; Gitea has no conditional requests |
| README connection scoping | composite PK, `get_repo(..., connection_id)`, webhook lookup | `test_multi_connection.py`, `test_review_fixes.py`, `test_readpath_scope.py`, `test_repo_allowlist.py` | Audit rows store `connection_label`, not the connection id |
| README honest unknown | `_FORBIDDEN`→unknown, `policy.evidence_for` | `test_github_live.py`, `test_gitea_interrogate.py`, `test_scorecard_api.py` | Default-pass fallthrough (as SC-005); single "Insufficient scope" message even for platform gaps |
| README 31 checks | `domain/checks/` (32: 10/7/4/6/5) | `test_check_eval.py::test_catalog_has_exactly_31_checks` (asserts 32) | README says 31 (L54, L77, L191); `app_flow.py:75` docstring also says 31 |
| README tiers degrade | `checks/_caps.py`, `remediation.resolve_kind` | `test_remediation_readonly.py`, `test_bulk_remediation.py`, `test_gitea_contract.py` | Raw-API path may send `settings_patch` to Gitea (unverified) |
| README `.hangar.json` | `domain/repo_config.py`, detection `_read_suppressions` | `test_repo_config.py`, `test_check_eval.py`, `test_github_live.py`, `test_gitea_interrogate.py` | All-suppressed scores 100; "next sync" not tested through the poller |
| README Connect with GitHub | `providers/github/app_flow.py` | `test_github_app_flow.py` (13, respx) | App manifest disables webhooks; defaults to writable |
| README BYO App/PAT | `github/adapter.py:150-200` | `test_github_live.py`, `test_credential_reuse.py` | none |
| README GHES / GHEC-DR | `github_api_base` | `test_github_host_derivation.py`, `test_ghes_flow_uses_enterprise_urls` | Rests on URL derivation only |
| README Gitea first-class | `providers/gitea/*`, registry | `test_gitea_*` (respx) | "designed-for" vs "first-class"; no ETag; 50-repo cap; contributing path; no settings patch |
| README fail-closed startup | `config.validate_startup` | `test_auth_mode.py`, `test_oidc_tls_trust.py`, `test_database_url.py` | Legacy-only error text; quickstart defaults to disabled |
| README webhook HMAC | `main.py:122-158`, `verify_webhook` | `test_security_fixes.py`, `test_webhook_signature.py`, `test_gitea_webhook_signature.py` | App manifest disables webhooks |
| README credentials fail closed | `connections.add_connection`, adapter `_client`, `crypto._fernet` | `test_security_fixes.py`, `test_github_live.py`, `test_remediation_pr_first.py`, `test_gitea_remediation.py` | A credential-less read-only connection is accepted and served by `DemoProvider`, so it looks like a healthy empty connection |
| README forward-auth / OIDC | `auth/forward_auth.py`, `auth/oidc*.py` | `test_auth_header_trust.py`, `test_auth_oidc_*.py`, `test_oidc_tls_trust.py` | Example compose drops allowlists, and an empty allowlist admits every authenticated user (`config.py:69`) |
| README least-privilege scopes | `app_flow.py:72-89`, `_WRITE_CAPS` | `test_github_app_flow.py`, `test_security_fixes.py` | Manifest lacks `administration: write` (needed for alert/security-update settings) and read-only lacks `contents/actions/pull_requests: read` (from GitHub API knowledge, unverified) |
| README Fernet at rest | `persistence/crypto.py` | `test_credential_encryption.py`, `test_crypto_key_coercion.py` | Any string is accepted as a key (SHA-256 fold, no KDF); OIDC session reuses the secret key |
| README PR-first, never push | as SC-008 | as SC-008 + `test_idle_hangar_makes_no_mutations` | Commits go to a new `hangar/<check>` branch; failures are not audited |
| README / spec "Mark merged" | `remediation.py:174-205`, `policy.effective_status` | `test_review_fixes.py`, `remediation.spec.ts` | Local click → `fixed` → **pass** with no provider read; sync never reconciles `RemediationRow`; `settings_patch` also persists `fixed` without a re-read |
| README license | `LICENSE` (AGPL-3.0) | none | README says only "See repository for license details" |

### Extra findings
- **Compose forwarding.** The example compose drops access-control settings (`HANGAR_FORWARD_AUTH`, `_ALLOWED_USER`, `HANGAR_TRUSTED_PROXY_SECRET`, `HANGAR_ALLOW_PUBLIC_BIND`, `HANGAR_OPERATOR`), all OIDC tuning and allowlists, the session settings, `HANGAR_BASE_URL`, `HANGAR_GITHUB_APP_PUBLIC`, the Postgres port/db/user/sslmode, and the poller tuning. `config.py` reads all of these. The production `deploy/docker-compose.yml` uses `env_file: .env`, so it forwards everything.
- **Postgres:** never executed in tests or CI.
- **arm64:** never executed. It is built only by QEMU cross-build.
