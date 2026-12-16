# Implementation Plan: First-Run Journey

**Branch**: `014-first-run-journey` | **Date**: 2026-12-16 | **Spec**: [spec.md](spec.md)
**Input**: Feature specification from `specs/014-first-run-journey/spec.md`

## Summary

Make the first ten minutes work for a maintainer with Docker Compose and no checkout: two
version-pinned Compose files under `deploy/quickstart/` (a real instance and an isolated demo
project), a guide (`docs/quickstart.md`) whose runnable blocks are executed verbatim by a
packaged journey in CI, a server-computed first-run guide (`GET /api/v1/first-run`) rendered on
the overview, a demo banner on every screen, and accessibility fixes across the shell and
screens. The packaged Playwright journey proves refresh, deep links, restart, a provider error
with retry, a narrow viewport and keyboard traversal against the real image. The human timed
runs are owner evidence (one issue).

## Technical Context

**Language/Version**: Python 3.12+ (backend, FastAPI), TypeScript 5.6 / React 19 (frontend)
**Primary Dependencies**: FastAPI, SQLAlchemy async, structlog; React Query, react-router 7;
Playwright 1.62 (packaged journey); PyYAML (tests, already a dev dependency)
**Storage**: unchanged — no migration (first-run state is derived, never stored)
**Testing**: pytest (TestClient, respx), vitest + Testing Library, Playwright (packaged)
**Target Platform**: the published image on linux/amd64 (journey job); smoke stays per-platform
**Project Type**: web application (backend + SPA) plus deploy files and docs
**Performance Goals**: `/api/v1/first-run` reuses `load_fleet` (one pass, no N+1, no provider
call); journey empty-dir→useful-demo < 600 s machine time
**Constraints**: reads never hit the provider; demo isolation by Compose project; no new env var
that touches a security gate
**Scale/Scope**: 1 new endpoint, 2 Compose files, 1 guide, 1 runner, 1 Playwright suite, 1 CI
job, ~10 frontend components touched for accessibility

## Grounding (anchors verified against `main` @ `1e1858d`)

The prompt carries no file anchors; the seams were mapped directly:

| Seam | Where | Finding |
|---|---|---|
| Demo seeding | `services/sync.py:133` `ensure_seed`, `persistence/seed.py` `seed_if_empty` | Seeds only when the connections table is empty; fixtures are `is_demo=True` |
| Demo labels | `RemediationControl.tsx:89,263`, `bulk.ts:32`, `RepoDetail.tsx:242`, `Providers.tsx:149` | Simulated actions already labelled per action; no shell-wide demo indicator |
| Access posture | `auth/posture.py` `build_posture`, `api/system.py:54` | `evaluation`, `encryption.can_store`, `credentials.demo` count already exist |
| Fleet load | `api/deps.py:40` `load_fleet` | Repos, connections, policy and remediation overlay in one call |
| Determination | `domain/policy.py:75` `determination`, `Check.tier_for` (`domain/models.py:303`) | Reused as-is for the target and the safest action |
| Deep link | `providers/base.py:420` `RepoProvider.deep_link` via `provider_for` | Provider-built, as Principle I requires |
| Retry | `api/providers.py:331` `POST /providers/{id}/sync` | Reused by "Retry sync" |
| Empty state | `screens/Overview.tsx:31` | "No repositories yet" + button; no guidance beyond it |
| Sidebar | `app/Sidebar.tsx:63` | Nav items are `div onClick` — not keyboard reachable; footer claims "fail-closed behind Traefik" in `disabled` mode |
| Repo table / scorecard | `RepoTable.tsx:81,103`, `ScorecardMatrix.tsx:64,85` | Sort headers, rows, fail counts and repo cells are mouse-only; status cells have only `title` |
| Quickstart today | `README.md:16-19`, `deploy/docker-compose.example.yml` | Needs a checkout (ledger `README-QUICKSTART`, `SC-006`: contradicted) |
| `.env.example` image | `deploy/.env.example:310` | Comment pins `:0.1.0`, three releases stale |
| Settings trace | `backend/tests/unit/test_settings_trace.py` | Compose files must deliver every documented setting via `env_file`; extended to `deploy/quickstart/compose.yaml` |
| Packaged smoke | `scripts/release/smoke_image.sh`, `frontend/playwright.config.ts` | Packaged mode runs `tests/packaged` only; the journey gets its own config so the smoke is unchanged |

## Constitution Check

| Principle | Gate | Status |
|---|---|---|
| I Provider-agnostic | Deep link built by `provider_for(conn).deep_link`; first-run service has no platform string; connection-scoped target key | PASS |
| II PR-first | The safest action is never a write; `preview` writes nothing (spec 009) | PASS |
| III Fail closed | New endpoint under `/api/v1` behind the access middleware; no new env var; quickstart `.env` sets the access mode explicitly (compose.yaml supplies no default for it); demo cannot read the live `.env` | PASS |
| IV Checks are data | No check logic in the SPA; target chosen in the service from catalog + policy | PASS |
| V Homelab simplicity | Two small Compose files, no new service; SQLite default | PASS |
| VI Observability | `/health` documented as the check; reads cached state only | PASS |
| VII Typed contracts | Endpoint added to `openapi.yaml`; SPA types regenerated; states are enums | PASS |
| VIII Honest state | Steps computed from recorded state; demo labelled on every screen; sidebar footer fixed to the real mode; automated timing never presented as the human measure | PASS |

Post-design re-check: PASS (no Complexity Tracking entries).

## Project Structure

### Documentation (this feature)

```text
specs/014-first-run-journey/
├── plan.md, research.md, data-model.md, quickstart.md, tasks.md
├── contracts/first-run-api.md      # GET /api/v1/first-run
├── contracts/journey.md            # guide markers, runner substitutions, report
├── contracts/timed-run-record.md   # owner procedure + recording template
└── checklists/requirements.md
```

### Source Code (repository root)

```text
deploy/quickstart/compose.yaml            # NEW real instance (pinned tag, env_file .env)
deploy/quickstart/demo.compose.yaml       # NEW isolated demo project
deploy/.env.example                       # image comment version-matched
docs/quickstart.md                        # NEW the published guide (journey markers)
backend/src/hangar/services/first_run.py  # NEW derive steps + target
backend/src/hangar/api/system.py          # GET /api/v1/first-run
specs/001-fleet-control-plane/contracts/openapi.yaml  # FirstRun schema
backend/tests/unit/test_quickstart_files.py           # NEW version match, isolation, markers
backend/tests/unit/test_settings_trace.py             # + quickstart compose
backend/tests/integration/test_first_run.py           # NEW every state
frontend/src/components/FirstRunGuide.tsx  # NEW
frontend/src/components/DemoBanner.tsx     # NEW
frontend/src/app/{App,Sidebar}.tsx         # skip link, main landmark, nav links, focus, footer
frontend/src/components/{RepoTable,ScorecardMatrix,ErrorState,widgets}.tsx  # a11y
frontend/src/screens/*.tsx                 # loading role=status, zero results, check anchors
frontend/src/index.css                     # focus-visible, responsive shell
frontend/tests/unit/first-run.test.tsx, a11y-shell.test.tsx   # NEW
frontend/tests/journey/*.spec.ts           # NEW packaged journey
frontend/playwright.journey.config.ts      # NEW
scripts/quickstart/run_journey.py          # NEW runner
.github/workflows/first-run.yml            # NEW CI job
docs/release/ledger.toml                   # new FIRST-RUN-* claims
```

**Structure Decision**: existing web-app layout; the journey runner lives beside the release
scripts under `scripts/` and is unit-tested for its block extraction.

## Complexity Tracking

None.
