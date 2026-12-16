# Tasks: First-Run Journey (spec 014)

**Input**: `specs/014-first-run-journey/` (spec, plan, research, data-model, contracts)
**Tests**: required (Constitution VII; every FR is test-backed). Gates: backend
`ruff check . && mypy && pytest`; frontend `npm run lint && npm run build && npm test`.

## Phase 1: Setup

- [X] T001 Verify baselines on `main` (backend 1162 passed / 2 skipped; frontend 90)

## Phase 2: Foundational — deploy files and the guide (US1, US2)

- [X] T002 [P] [US1] `deploy/quickstart/compose.yaml`: `name: hangar`, pinned tag, `HANGAR_IMAGE`
  override, `env_file: .env`, loopback 8000, named volume, healthcheck, no access-mode default
- [X] T003 [P] [US2] `deploy/quickstart/demo.compose.yaml`: `name: hangar-demo`, own volume,
  container name, loopback 8001, no env_file, seeding on, `disabled` mode
- [X] T004 [US1] `docs/quickstart.md` with journey markers (fetch, demo-up, env, up, health,
  restart, leave-demo), protect-access, connect read-only, first sync, review a finding,
  troubleshooting, stop/upgrade; anchors used by the SPA
- [X] T005 [P] [US1] `deploy/.env.example`: version-matched `HANGAR_IMAGE` comment; pointer to
  the guide; `docker-compose.example.yml` header points to the guide
- [X] T006 [US1] `backend/tests/unit/test_quickstart_files.py`: versions equal (guide, both
  Compose files, `.env.example`, pyproject, package.json); demo isolation (project, volume,
  container, port, no env_file, seeding); live compose has no seeding default and no access
  default; markers present in order; tag URLs map to files that exist
- [X] T007 [US1] Extend `test_settings_trace.py` to cover `deploy/quickstart/compose.yaml`

## Phase 3: US3 — first-run guidance (backend)

- [X] T008 [US3] `services/first_run.py`: demo summary, five steps, target selection, safest
  action via `tier_for` + `provider_for(...).deep_link`
- [X] T009 [US3] `GET /api/v1/first-run` in `api/system.py`
- [X] T010 [US3] OpenAPI `FirstRun` schemas + path; `npm run gen:api`
- [X] T011 [US3] `tests/integration/test_first_run.py`: evaluation vs protected; no key; no
  connection; waiting; failed attempt → attention + retry action; success; read-only target →
  deep_link from adapter; writable PR-tier → preview; report-tier → guidance; clear fleet;
  demo-only target simulated; mixed; suppressed/disabled checks skipped; unreadable credential
  skipped; same-named repos across connections keyed by connection; no provider call; auth

## Phase 4: US2/US3 — SPA guidance and demo banner

- [X] T012 [US3] `useFirstRun` + `retrySync` in `lib/api.ts`; docs URL helper (version-matched)
- [X] T013 [US3] `components/FirstRunGuide.tsx` (ordered list, text states + glyphs, actions,
  retry with error toast, error + retry for the panel itself)
- [X] T014 [US2] `components/DemoBanner.tsx` in the shell (demo + mixed wording, leave link)
- [X] T015 [US3] Overview: guide on empty state and above the populated overview while incomplete
- [X] T016 [US3] RepoDetail: `id="check-<id>"` anchors, scroll + focus on hash
- [X] T017 [US2/US3] `tests/unit/first-run.test.tsx`, `demo-banner.test.tsx`
  - Done in `first-run.test.tsx` (DemoBanner cases included there; no separate file).

## Phase 5: US4 — accessibility

- [X] T018 [US4] App shell: skip link, `<main id="main">`, focus to `h1` on route change, Topbar
  untouched except semantics
  - Focus moves to the `<main>` region (named after the screen; title set), not the `h1`.
- [X] T019 [US4] Sidebar: `<nav>` + `Link` items with `aria-current`; footer reflects real mode (F3)
- [X] T020 [US4] RepoTable: sort buttons with `aria-sort`, repo name links, CI cell accessible name
  - The table is a div grid, not `role="table"`, so `aria-sort` does not apply; each sort
    button's accessible name states the direction instead.
- [X] T021 [US4] ScorecardMatrix: repo links, fail-count buttons, status cells with accessible
  names; Scorecard zero-results message
- [X] T022 [US4] Loading `role="status"` on all screens; ErrorState `role="alert"`
- [X] T023 [US4] `index.css`: `:focus-visible`, `.sr-only`, responsive shell/grids ≤ 720 px,
  reduced motion
- [X] T024 [US4] `tests/unit/a11y-shell.test.tsx` (+ update `sidebar.test.tsx` if needed)

## Phase 6: US5 — packaged journey

- [X] T025 [US5] `scripts/quickstart/run_journey.py` (extract, substitute, run, verify, report)
- [X] T026 [US5] `backend/tests/unit/test_journey_runner.py` (extraction order, S1 rewrite only
  in fetch, missing marker fails)
- [X] T027 [US5] `frontend/playwright.journey.config.ts` + `tests/journey/{demo,live,restart}.spec.ts`;
  tsconfig/eslint include
- [X] T028 [US5] `.github/workflows/first-run.yml` (build, node, playwright, runner, artifact)

## Phase 7: Polish & evidence

- [X] T029 Ledger: append `FIRST-RUN-QUICKSTART`, `FIRST-RUN-GUIDANCE`, `FIRST-RUN-ACCESSIBILITY`,
  `FIRST-RUN-TEN-MINUTES`, `FIRST-RUN-REAL-ONBOARDING`; render + check
- [X] T030 CHANGELOG [Unreleased] bullets; CLAUDE.md SPECKIT pointer
- [X] T031 File the owner-evidence issue (timed first-time run + real onboarding)
  - Filed as #246.
- [X] T032 Full gates (backend, frontend, ledger, inventory, ruff format on new files)
- [X] T033 Adversarial review of the diff; regression tests for every confirmed defect
- [X] T034 PR; CI watched to completion; packaged evidence recorded only for an observed pass
