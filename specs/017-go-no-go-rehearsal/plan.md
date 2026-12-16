# Implementation Plan: Go/No-Go Rehearsal

**Branch**: `017-go-no-go-rehearsal` | **Date**: 2026-12-16 | **Spec**: [spec.md](spec.md)

## Summary

Compose the existing packaged rehearsals into one frozen-candidate go/no-go rehearsal, add the
missing operator-journey rehearsal against a disposable real Gitea fleet, and add the decision
tooling that stops at a recommendation:

- `scripts/release/operator_rehearsal.py` (new, stdlib) — protected access, scoped sync, score
  explanation, stale-data recovery, reviewed PR, verified pass, audit review on the packaged image
  against `gitea/gitea:1.24.6` started on the runner.
- `scripts/release/go_no_go.py` (new, stdlib) — `freeze`, `record`, `promises`, `check-decision`,
  `verify-public`. Reuses `scripts/release/promotion.py`'s anonymous registry client for
  `verify-public` (no second registry client).
- `.github/workflows/go-no-go.yml` (new) — per claimed platform: build (or pull a frozen ref on
  `workflow_dispatch`), `freeze`, `run_journey.py` (spec 014), `operator_rehearsal.py`,
  `rehearse.py` (spec 007); then a `record` job aggregates. `contents: read`, no secrets, no push.
- Docs: `docs/release/go-no-go.md` (runbook, coverage, triggers),
  `docs/release/decision-record.template.toml`, `docs/release/announcement-draft.md`,
  `docs/release/tester-feedback.template.md`; links from `docs/release/README.md`.
- Ledger: five appended claims (`GNG-*`), owner-held ones `unverified` with the owner issue.

## Technical Context

**Language/Version**: Python 3.14 (stdlib only for scripts, as `rehearse.py`, `promotion.py`)

**Primary Dependencies**: Docker on the runner; `gitea/gitea:1.24.6` (same pin as
`gitea-live.yml`); the previous release digest already pinned in `image.yml`

**Storage**: none (reports as JSON/Markdown artifacts)

**Testing**: pytest unit tests in `backend/tests/unit/` load the scripts with `importlib` (the
`test_journey_runner.py` pattern); the Docker-backed run is the CI workflow

**Target Platform**: GitHub-hosted `ubuntu-24.04` and `ubuntu-24.04-arm`

**Project Type**: release tooling + docs (no product code change)

**Constraints**: publishes nothing; loopback-only publishes; no generated secret in any artifact

## Grounding (anchors verified on `main` 0725f1c)

| Anchor | Verified |
|---|---|
| `scripts/quickstart/run_journey.py` `main(--image, --report-dir)` writes `journey-report.json` `{result, image, steps[{step, seconds, exit}], failed_step}` | yes |
| `scripts/ops/rehearse.py` `--image --previous --platform --report-dir` writes `rehearsal-report.json` `{result, image, revision, head, scenarios[{name, result, elapsed_seconds, error}]}` | yes |
| `.github/workflows/image.yml` pins `PREVIOUS_IMAGE` (v0.3.11 index digest) and reads `deploy/platforms.json` | yes |
| `scripts/release/promotion.py` `Registry.for_repo`, `digest_of`, `get_manifest`, `platform_digests`, `verify` (anonymous) | yes |
| `scripts/release_ledger.py` reads `docs/release/ledger.toml`; adopted decision is `decision[0]`, `gating` list | yes |
| API: `POST /api/v1/providers` (`provider_type=gitea`, `credential`, `owner`, `base_url`, `writable`, `repo_allowlist`), `POST /providers/{id}/sync` (202), `GET /providers`, `GET /providers/{id}/repos`, `GET /repos/{c}/{r}` (`score`, `freshness`, `check_groups`), `GET …/remediation-preview` (`plan_digest`), `POST …/remediate` (`idempotent_hit`), `POST …/reconcile` (`verified`), `GET /providers/audit` | yes — exercised against a local Gitea 1.24.6 + uvicorn during planning |
| forward-auth: `HANGAR_TRUSTED_PROXY_SECRET` via `X-Hangar-Proxy-Secret`, `HANGAR_FORWARD_AUTH_ALLOWED_USER`; untrusted → 403 | yes (local probe: 403/403/403/403/200) |
| Demo connections are skipped by sync (`sync.demo_skipped`); a demo merge is `fixed`, never `verified` | yes — why the fleet is Gitea, not demo |

## Constitution Check

| Principle | Status |
|---|---|
| I Provider-agnostic | No product code changes. The rehearsal drives the public API; Gitea strings live only in the rehearsal script. |
| II PR-first | The rehearsal asserts the PR is opened from the approved preview, the default branch does not move, a repeat is idempotent, and the merge is done by a separate reviewer account. |
| III Fail closed | Protected access is rehearsed in forward-auth with a proxy secret; no new access surface or env var; workflow uses no secret. |
| IV Checks are data | Untouched. |
| V Simplicity | Stdlib scripts; one workflow; reuses spec 005/007/014 tooling instead of duplicating it. |
| VI Resilience | The stale-data step asserts the last good snapshot survives a provider outage, the failure is named, and recovery is fresh. |
| VII Typed contracts | No contract change. Tests pin every rule. |
| VIII Honest state | Recommendation never `go`; owner-held rows stay `unverified`; a local build is not a release digest; secret scan on artifacts. |

No violations; no Complexity Tracking entries.

## Project Structure

```text
scripts/release/operator_rehearsal.py      # new
scripts/release/go_no_go.py                # new
.github/workflows/go-no-go.yml             # new
docs/release/go-no-go.md                   # new runbook
docs/release/decision-record.template.toml # new
docs/release/announcement-draft.md         # new (draft, never posted here)
docs/release/tester-feedback.template.md   # new
docs/release/README.md                     # files table: four rows
docs/release/ledger.toml, LEDGER.md        # five appended claims
backend/tests/unit/test_go_no_go.py        # new
backend/tests/unit/test_operator_rehearsal.py # new
```
