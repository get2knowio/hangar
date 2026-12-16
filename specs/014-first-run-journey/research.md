# Research: First-Run Journey (spec 014)

## Decision 1 — Distribute two files at the release tag, not a checkout or an installer script

- **Decision**: `deploy/quickstart/compose.yaml` and `deploy/quickstart/demo.compose.yaml`,
  fetched with `curl` from `raw.githubusercontent.com/get2knowio/hangar/v<VERSION>/…`.
- **Rationale**: the prompt requires "no checkout" and "version-matched files". A tag URL is
  immutable for a release and needs no credentials (the repo is public). An install script
  (`curl | sh`) would hide the steps the operator should see.
- **Alternatives**: a `docker run` one-liner (no healthcheck, no named volume, no restart
  policy); the existing `docker-compose.example.yml` (documented as needing a checkout, carries
  a fixed `container_name: hangar` that collides with a demo on the same host, and the Postgres
  profile is noise for a first run). It stays as the adopter example; the guide does not use it.

## Decision 2 — Isolate the demo by Compose project

- **Decision**: `demo.compose.yaml` declares `name: hangar-demo`, a volume `data` (so
  `hangar-demo_data`), `container_name: hangar-demo`, port `127.0.0.1:8001`, no `env_file`,
  `HANGAR_SEED_DEMO_DATA: "true"` and `HANGAR_ACCESS_MODE: disabled`. `compose.yaml` declares
  `name: hangar`, volume `data` (`hangar_data`), port `127.0.0.1:8000`, `env_file: .env`.
- **Rationale**: isolation that does not depend on the operator remembering a flag. `down -v` is
  project-scoped, so the demo teardown cannot reach `hangar_data`. Reading no `.env` means the
  demo never holds the real encryption key, so it cannot decrypt anything real even if a volume
  were swapped.
- **Alternatives**: a demo toggle on the real instance (mixes fixtures with real rows; seeding is
  first-boot only so turning it off later leaves fixtures behind); a hard refusal to add live
  connections on a demo instance (breaks the mixed instances the test suite and spec 003 rely
  on — recorded as an owner decision instead).

## Decision 3 — Server-computed first-run state

- **Decision**: `GET /api/v1/first-run`, built by `services/first_run.py` from
  `build_posture`'s inputs, `load_fleet("all")` and each connection's recorded attempt.
- **Rationale**: Constitution VII (structured fields, single source) and VIII (computed from real
  state). The same reads the overview already does; no provider call.
- **Alternatives**: deriving steps in the SPA from `/access`, `/providers` and `/fleet/overview`
  (three requests, logic duplicated client-side, no single test seam).

## Decision 4 — The safest next action is tier-derived and read-only

- **Decision**: `tier_for(granted)` → `link` ⇒ `deep_link` (adapter URL), `pr`/`patch` ⇒
  `preview` (SPA route to the repo at that check; the preview itself writes nothing), `report` ⇒
  `guidance` (catalog anchor). A connection whose credential is missing or unreadable is skipped.
- **Rationale**: Principle II — the guide never suggests a write; the operator confirms writes in
  the existing spec 009 flow.

## Decision 5 — Execute the guide; do not paraphrase it

- **Decision**: runnable blocks in `docs/quickstart.md` are preceded by
  `<!-- journey:<step> -->`. `scripts/quickstart/run_journey.py` extracts them in order and runs
  each with `bash -euo pipefail` in one empty working directory, applying exactly two declared
  substitutions (tag URL → checkout `file://` URL; `HANGAR_IMAGE` exported). Everything the
  runner does besides that is verification (Playwright, `docker volume inspect`) or cleanup.
- **Rationale**: "using only published instructions" and "capture every undocumented step" are
  only provable if the instructions are the test. A hermetic test asserts the markers exist in
  the required order, so deleting a step from the guide fails before CI.
- **Alternatives**: a hand-written script that mirrors the guide (drifts silently).

## Decision 6 — Journey job separate from the smoke

- **Decision**: `.github/workflows/first-run.yml`, linux/amd64 only, its own Playwright config
  (`playwright.journey.config.ts`, `tests/journey/`).
- **Rationale**: the spec 005 smoke must stay byte-for-byte the release gate; the journey is a
  product-journey proof that is not platform-specific (the smoke already covers both platforms).

## Decision 7 — Accessibility approach

- **Decision**: semantic elements first (`nav` + `Link`, `button` for sort/actions, `main`
  landmark with skip link), `:focus-visible` outline in global CSS, `role="status"` for loading,
  `role="alert"` for errors, `aria-label`/visually-hidden text for glyph-only cells, CSS media
  queries for ≤ 720 px (stacked shell, wrapping grids, scroll-in-region tables), focus moved to
  the screen's `h1` on route change.
- **Rationale**: WCAG 2.2 AA behaviours the prompt lists, without a component-library migration.
  No automated axe dependency is added (YAGNI); behaviours are asserted directly.

## Findings — undocumented or wrong steps (FR-016)

Each finding is corrected in this spec and retested by the named proof.

| # | Found | Correction | Retest |
|---|---|---|---|
| F1 | README's "no source checkout" command names `deploy/docker-compose.example.yml`, which exists only in a checkout | Guide downloads two files at the tag into an empty dir | Packaged journey runs from an empty dir |
| F2 | `deploy/.env.example` pins `HANGAR_IMAGE=…:0.1.0` (three releases stale) | Version-matched; test enforces | `test_quickstart_files.py` |
| F3 | Sidebar footer says "Remote-User · fail-closed / behind Traefik" in `disabled` mode | Footer reflects the actual mode | `a11y-shell.test.tsx` |
| F4 | Nothing tells a first-time operator that `/health` may say `degraded` (stale connection) and what that means | Guide's health step names both | Journey health block |
| F5 | The example Compose file's fixed `container_name: hangar` makes a second (demo) instance on one host collide | Separate project/container/port for the demo | Journey runs both at once |
| F6 | Copying the 310-line `.env.example` is the only documented start; it predefines unrelated settings (`HANGAR_DOMAIN`, header names) | Three-line `.env` in the guide; `.env.example` stays the reference | Journey `.env` block |
| F7 | No documented way to generate `HANGAR_SECRET_KEY` without Python on the host | `openssl rand` form, with a `docker run` fallback | Journey `.env` block (openssl) |
| F8 | No documented way to leave a demo; seeding is first-boot only, so turning the flag off keeps fixtures | Demo is its own project; `down -v` there only | Journey asserts live volume survives |
| F9 | Sidebar, repo table, scorecard rows and sort headers are mouse-only | Links/buttons | Journey keyboard traversal + vitest |

Found while building and running the journey (retested by the named test; the Playwright
phases were also run locally against the built SPA served by the backend, with Chrome — not
against the image, which needs Docker):

| # | Found | Correction | Retest |
|---|---|---|---|
| F10 | CI pass and fail used the same glyph (`●`), told apart by color alone | `✓` / `✕` plus text | `status.test.ts` |
| F11 | Scorecard rows were keyed by repo name only: same-named repos on two connections collided | Keyed by connection + repo | `a11y-shell.test.tsx` (fails without the fix) |
| F12 | The sidebar showed a forward-auth footer while `/me` was still loading (a guessed mode) | Nothing is said until the mode is known | `a11y-shell.test.tsx` |
| F13 | "Back" on a repo opened from a fresh deep link left the app | Falls back to the overview | Journey deep-link tests |
| F14 | The guide said `/health` can report `degraded`; the root `/health` is liveness only | Guide names `/api/v1/health` for freshness | `test_journey_runner.py`, runner verification |
| F15 | The guide said adding a connection starts its first sync; it waits for the scheduled poll (5 min) | "Sync now" on the waiting step; guide corrected | `test_first_run.py`, journey `live` |
| F16 | At 360 px the visually hidden labels inside the scorecard escaped their scroll region and made the page 1568 px wide | Scroll regions are the labels' containing block | Journey `demo` narrow test (fails without the fix) |
| F17 | At 360 px the Providers card's Refresh / Manage repos / Remove buttons were pushed out of the scrolling body, out of sight | Narrow screens wrap rows of controls (generic CSS rule; Providers.tsx unchanged) | Journey `demo` narrow test (fails without the fix) |
| F18 | The review step's button said "Open the finding" when it opened the check's guidance in the catalog | Labelled by what it opens | `test_first_run.py` |

Findings discovered while running the journey in CI are appended here with the retest run URL.

CI: the packaged journey passed on its first run in CI and again at `9ed38e3`
(https://github.com/get2knowio/hangar/actions/runs/49877319092/job/153703288655); it surfaced no
new product finding. CodeQL flagged hand-rolled regex escaping in a journey spec (test code), fixed
the same day.
