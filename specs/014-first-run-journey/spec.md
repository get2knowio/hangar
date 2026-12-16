# Feature Specification: First-Run Journey — from an empty directory to a useful Hangar in ten minutes

**Feature Branch**: `014-first-run-journey`

**Created**: 2026-12-16

**Status**: Draft

**Input**: "Before We Announce" prompt 10, *Make the first ten minutes work* (verbatim):

> Specify a first-run journey for a maintainer with Docker Compose and no checkout. Provide
> version-matched files and commands from an empty directory, a health check, a clear empty
> state and an optional isolated demo using HANGAR_SEED_DEMO_DATA. Label simulated actions and
> explain how to leave the demo without mixing fixtures with real data or deleting a live
> volume. Guide the user to protected access, a scoped read-only connection, a first sync, a
> failing check and the safest available next action.
>
> Have a new tester reach a useful demo within ten minutes using only published instructions.
> Time real onboarding separately, recording external setup delays. Exercise keyboard
> navigation, focus, narrow screens, non-color status cues, loading, zero results, provider
> errors and retry. Automate the packaged journey with Playwright and verify refresh, deep links
> and restart. Capture every undocumented step and retest after correcting it.

Scope header (parent session, batch 6): everything provable hermetically or in CI (which has
Docker, so a packaged Playwright run observed passing counts as `packaged` evidence) is built
and proven here. The two human-only parts — **a first-time tester's timed ten-minute run** and
**timing real onboarding against a real provider** — are written as a precise procedure, filed
as ONE owner-evidence issue, and recorded as unverified in the release ledger. Lanes: this spec
owns `deploy/` (quickstart files, `.env.example`), demo labelling, the empty state, first-run
guidance in the UI, accessibility fixes across screens, the packaged Playwright journey and its
CI job, and `docs/quickstart.md`. Spec 013 owns the Providers screen and connection flow (this
spec touches it only for generic accessibility attributes); spec 015 owns the README.

## Clarifications

### Session 2026-12-16 (unattended; recommended answers auto-accepted)

- Q: What does "no checkout" mean for the files the maintainer needs?
  → A: The maintainer downloads exactly two small files — `compose.yaml` (the real instance) and
  `demo.compose.yaml` (the optional demo) — from `deploy/quickstart/` **at the release tag that
  matches the image** (`https://raw.githubusercontent.com/get2knowio/hangar/v<VERSION>/…`), with
  `curl`, into an empty directory. Nothing else is cloned or built. The guide is
  `docs/quickstart.md`; its one `HANGAR_VERSION=` line, the image tag pinned in both Compose
  files and the product version (`backend/pyproject.toml`, `frontend/package.json`) MUST be
  equal, enforced by a test, so the guide, files and image can never drift apart.
- Q: How is the demo isolated from real data?
  → A: By deployment, not by a flag on the real instance. The demo is a **separate Compose
  project** (`name: hangar-demo`) with its own named volume, its own container name and its own
  loopback port (`127.0.0.1:8001`), and it reads no `.env` — so it can never receive the real
  instance's encryption key or credentials, and the real instance (`name: hangar`, port 8000,
  volume `hangar_data`) never sees a fixture. Leaving the demo is
  `docker compose -f demo.compose.yaml down -v`, which deletes only the demo project's volume;
  the guide says so and the packaged journey proves the live volume survives it.
- Q: Should a demo instance refuse to store live credentials?
  → A: Not in this spec. The backend test suite and spec 003's credential paths run on mixed
  instances (`HANGAR_SEED_DEMO_DATA=true` plus live connections), so a hard refusal is a product
  decision with a wide blast radius. Instead, every instance that holds demo fixtures says so on
  every screen, and when fixtures sit beside live connections the banner names the mix and how
  to separate them. A hard refusal is recorded as an **owner decision** in the PR.
- Q: Where is the first-run guidance computed?
  → A: On the server, from real state, as a new read endpoint `GET /api/v1/first-run` (contract
  in `contracts/first-run-api.md`). It reads the access posture, the stored connections, their
  recorded sync attempts and the cached snapshots — never a provider (reads never hit the
  provider). The SPA renders it; it never infers a step client-side (Constitution VII).
- Q: Which steps does the guide have?
  → A: Five, in order: `protect_access` (an access mode other than `disabled`), `encryption_key`
  (a key that can store credentials), `connect` (at least one live connection; read-only is the
  recommended scope), `first_sync` (a live connection with a recorded successful sync; a failed
  first attempt is `attention` with its recorded outcome and a retry), `review_finding` (a
  failing check and the safest available next action for it).
- Q: What is "the safest available next action"?
  → A: For the chosen failing finding, the least-privileged action the check's tier on that
  connection allows, and never a write: `deep_link` (open the setting in the provider) when the
  connection is read-only or the check is link-tier; `preview` (open the fix preview, which
  reads and writes nothing until the operator confirms — spec 009) for PR/patch-tier checks on a
  writable connection; `guidance` (read the check's catalog entry) for report-only checks.
- Q: Which failing finding is chosen?
  → A: Deterministically: the enabled, unsuppressed failing check with the highest severity, then
  by connection label, repo id and catalog order. Live repos only; when the instance has no live
  connection but holds demo fixtures, the finding comes from the fixtures and is marked
  `simulated: true`.
- Q: How is "using only published instructions" enforced?
  → A: The guide's runnable blocks are marked (`<!-- journey:<step> -->`) and the packaged
  journey **executes those blocks verbatim** from an empty directory. Exactly two substitutions
  are made and both are printed in the run report: the release-tag download URL is rewritten to
  the checked-out files (the tag does not exist until release), and `HANGAR_IMAGE` points at the
  image built from the commit under test. A step the runner needs that the guide lacks cannot
  be performed — it fails the run — so an undocumented step is a red build, not a footnote.
- Q: What does the ten-minute budget mean for automation?
  → A: The journey records machine wall-clock time from the empty directory to the demo's first
  useful screen and fails if it exceeds 600 s. That is NOT the human measure: a first-time
  tester's timed run and a timed real onboarding (with external delays — Docker install, image
  pull, provider token creation — recorded separately) are owner evidence.
- Q: What does "useful demo" mean?
  → A: The demo's overview shows the fixture fleet with the demo banner, a failing check is
  reachable in one click from the first-run guide, and its next action is labelled simulated.
- Q: Which accessibility bar?
  → A: WCAG 2.2 AA for the exercised behaviours: every interactive element is reachable and
  operable by keyboard (Tab/Shift-Tab, Enter/Space) with a visible focus indicator; a skip link
  reaches the main region; focus moves to the new screen's main region (named after the screen, which also sets the document title) on navigation; no status is
  conveyed by color alone (each carries text or a glyph with an accessible name); loading states
  are announced (`role="status"`), errors are announced (`role="alert"`) and offer retry; at a
  360 px viewport the page has no horizontal scroll (wide tables scroll inside their own region).
- Q: Which browser checks run on the packaged image?
  → A: Playwright (Chromium) against the containers the guide starts: demo useful-screen, banner
  and simulated labels; live empty state and guide; keyboard traversal and focus; a narrow
  viewport; zero results; a provider error on a real (unreachable) host with retry; reload of a
  deep link; and restart of the stack with data and deep link intact.

## User Scenarios & Testing *(mandatory)*

### User Story 1 — Stand up a real, empty instance from an empty directory (Priority: P1)

A maintainer with Docker Compose and no checkout follows `docs/quickstart.md`: downloads two
version-matched files, writes a three-line `.env` (access mode and a generated encryption key),
starts the stack, and confirms it with the documented health check. The UI shows a clear empty
state that explains what to do next.

**Why this priority**: Without it there is no first run. Today the README's command needs a
checkout (ledger `README-QUICKSTART`, `SC-006`: contradicted).

**Independent Test**: In a fresh directory with only Docker, run the guide's blocks verbatim
against the built image; `/health` returns `{"status": "ok"}` and the overview shows the empty
state and the first-run guide.

**Acceptance Scenarios**:

1. **Given** an empty directory, **When** the maintainer runs the guide's download, `.env` and
   start blocks, **Then** `docker compose up -d --wait` returns with the container healthy and
   `curl -fsS http://127.0.0.1:8000/health` prints a JSON body with `"status":"ok"`.
2. **Given** the guide's `HANGAR_VERSION`, **When** it differs from the image tag in either
   Compose file or the product version, **Then** the hermetic suite fails.
3. **Given** a fresh instance, **When** the overview loads, **Then** it shows "No repositories
   yet", the five-step guide with each step's state in text, and the first incomplete step's
   action.
4. **Given** the `.env` omits `HANGAR_ACCESS_MODE`, **When** the stack starts, **Then** the
   container refuses to start and the guide's troubleshooting table names the message and fix.

### User Story 2 — Try the optional isolated demo, then leave it safely (Priority: P1)

A tester wants to see a populated Hangar before connecting anything. They start the demo
project, reach a useful screen within ten minutes, see every simulated thing labelled, and
leave the demo without touching a real instance's data.

**Why this priority**: The prompt's ten-minute promise is measured on this path.

**Independent Test**: Start the demo from the guide's block; the demo banner is visible on every
screen; the first-run guide's finding links to a failing check whose action reads "simulated";
`down -v` on the demo removes only `hangar-demo_*` volumes and the live instance stays healthy
with its volume.

**Acceptance Scenarios**:

1. **Given** the demo is running, **When** any screen loads, **Then** a banner says the data is a
   simulated demo, that actions are simulated and nothing is read from or written to a provider,
   and links to "Leave the demo".
2. **Given** a demo finding, **When** the operator opens its action, **Then** the preview and the
   result are labelled simulated (existing spec 009 labels) and the first-run target carries
   `simulated: true`.
3. **Given** both projects are running, **When** the guide's leave-the-demo block runs, **Then**
   the demo container and its volume are gone, the live volume still exists and the live
   instance still answers `/health`.
4. **Given** an instance with demo fixtures AND a live connection, **When** any screen loads,
   **Then** the banner states the instance mixes fixtures with live data and how to separate
   them (a fresh volume, or remove the demo connections after turning seeding off).

### User Story 3 — Be guided to protected access, a read-only connection, a first sync, a failing check and the safest next action (Priority: P1)

**Independent Test**: Hermetic: drive the instance through each state (evaluation mode, no key,
no connection, connection with failed first sync, synced with a failing check, read-only vs
writable connection) and assert the `GET /api/v1/first-run` steps, target and action; the SPA
renders each state and its action.

**Acceptance Scenarios**:

1. **Given** `disabled` mode, **Then** `protect_access` is `todo` and links to the access section
   of the guide; with `forward-auth` or `oidc` it is `done`.
2. **Given** no usable encryption key, **Then** `encryption_key` is `todo` and `connect` explains
   it is blocked until the key is set.
3. **Given** a live connection whose only attempt failed, **Then** `first_sync` is `attention`
   with the recorded outcome and the SPA offers "Retry sync", which queues a sync of that
   connection.
4. **Given** a synced read-only connection with a failing link- or PR-tier check, **Then** the
   target action is `deep_link` with the provider URL from the adapter (never built in core).
5. **Given** a synced writable connection with a failing PR-tier check, **Then** the action is
   `preview` and its link opens the repo page at that check; nothing is written.
6. **Given** a synced fleet with no failing check, **Then** `review_finding` is `done` with
   "No failing checks" and no target.

### User Story 4 — Use Hangar by keyboard, on a narrow screen, without relying on color (Priority: P2)

**Independent Test**: Vitest for component semantics; packaged Playwright for real keyboard
traversal, focus visibility and a 360 px viewport.

**Acceptance Scenarios**:

1. **Given** any screen, **When** the operator presses Tab first, **Then** a "Skip to main
   content" link receives visible focus and Enter moves focus to the main region.
2. **Given** the sidebar, **Then** every screen is reachable with Tab + Enter, and the current
   screen is announced (`aria-current="page"`).
3. **Given** the repo table and scorecard, **Then** each repo is a focusable link, sort headers
   are buttons that announce their sort state, and every status cell has a text name.
4. **Given** a 360 px viewport, **Then** the document has no horizontal overflow; the shell
   stacks and wide tables scroll inside their own region.
5. **Given** a slow load, **Then** the loading text is announced; **Given** a failed load,
   **Then** the error is announced and "Try again" retries.
6. **Given** the scorecard filtered to failing checks with nothing failing, **Then** it says so
   instead of rendering an empty grid.
7. **Given** `disabled` mode, **Then** the sidebar's access footer says there is no access
   control — it never claims "fail-closed behind Traefik" (an honest-state defect today).

### User Story 5 — The packaged journey is automated and gates the pull request (Priority: P1)

**Independent Test**: The CI job builds the image, runs the guide's blocks from an empty
directory, runs the Playwright journey, restarts the stack, reloads deep links, leaves the demo
and uploads a report with timings; it fails on any step.

**Acceptance Scenarios**:

1. **Given** a pull request, **When** CI runs, **Then** the "First-run journey (packaged)" job
   runs every marked block of the guide and the Playwright journey, and passes only if all pass.
2. **Given** the stack is restarted with the guide's restart block, **Then** the live connection
   created during the journey is still there and a deep link reloads to the same screen.
3. **Given** the run, **Then** the report records each step's duration and the empty-dir→useful
   demo time, which must be under 600 s.

### Edge Cases

- Port 8000 or 8001 already in use → `up` fails with Docker's bind error; the troubleshooting
  table names it and the one-line port override.
- `docker compose` older than the `--wait` flag (v2.17) → the guide states the minimum version.
- `openssl` unavailable for key generation → the guide gives the `docker run … python` fallback.
- A demo instance with `HANGAR_SEED_DEMO_DATA` later turned off keeps its fixtures (seeding is
  first-boot only); the banner keeps saying so until they are removed.
- `/api/v1/first-run` fails → the guide panel shows an error with retry; the rest of the screen
  still renders.
- A failing finding on a connection whose credential is missing/unreadable → not chosen as the
  target (it cannot be acted on); `connect`/`first_sync` explain the credential state instead.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The project MUST publish, under `deploy/quickstart/`, a `compose.yaml` (real
  instance) and a `demo.compose.yaml` (optional demo) that run with no source checkout, each
  pinning `ghcr.io/get2knowio/hangar:<VERSION>` overridable only by `HANGAR_IMAGE`, publishing on
  `127.0.0.1` only, with a healthcheck.
- **FR-002**: `docs/quickstart.md` MUST give, from an empty directory: prerequisites (with
  minimum versions), version-matched download commands, a minimal `.env` with an explicit
  access mode and a generated encryption key, start, health check, the optional demo, leaving the
  demo, protecting access, connecting read-only, the first sync, reviewing a failing check,
  restart, stop and troubleshooting.
- **FR-003**: The guide's version, both Compose files' pinned tag and the product version MUST
  be equal, enforced by a hermetic test; the `.env.example` image comment MUST use the same tag.
- **FR-004**: The demo MUST be a separate Compose project with its own volume, container name and
  port, MUST NOT read the real instance's `.env`, and MUST set `HANGAR_SEED_DEMO_DATA=true`;
  `compose.yaml` MUST NOT enable demo seeding by default.
- **FR-005**: The guide MUST explain how to leave the demo without deleting a live volume and
  without mixing fixtures with real data, and MUST warn that `down -v` on the real project
  deletes its data.
- **FR-006**: Every screen of an instance holding demo fixtures MUST show a demo banner stating
  that actions are simulated and nothing is read from or written to a provider, with a link to
  leave the demo; when fixtures coexist with live connections the banner MUST say so.
- **FR-007**: `GET /api/v1/first-run` MUST return the demo state, the five steps with structured
  states and the review target (contract `contracts/first-run-api.md`), computed from stored
  state only — no provider call — behind the same access boundary as every `/api/v1` route.
- **FR-008**: The safest next action MUST be derived from the check's tier on the target's
  connection and MUST never be a write; a deep link MUST come from the provider adapter.
- **FR-009**: The overview MUST show the first-run guide on the empty state and, while any step
  is incomplete, above the populated overview; each step's state MUST be conveyed in text.
- **FR-010**: The guide MUST offer "Retry sync" for a failed first sync, queueing a sync of that
  connection through the existing endpoint, and MUST surface a failure of that request.
- **FR-011**: All screens MUST meet the keyboard, focus, skip-link, non-color, loading/error
  announcement, narrow-screen and zero-results behaviours of User Story 4.
- **FR-012**: The sidebar's access footer MUST reflect the actual access mode.
- **FR-013**: A packaged journey runner MUST execute the guide's marked blocks verbatim in an
  empty directory (with only the two declared substitutions), drive the Playwright journey for
  the demo, the live instance and after a restart, leave the demo, verify the live volume
  survives, write a report with per-step timings, and fail on any undocumented step.
- **FR-014**: A CI job MUST run that runner against the image built from the pull request.
- **FR-015**: The first-time-tester timed run and the timed real onboarding MUST be specified as
  a procedure with a recording template, filed as one owner-evidence issue, and recorded in the
  ledger as unverified.
- **FR-016**: Every undocumented or wrong step found while building this spec MUST be recorded
  (`research.md` § Findings) with its correction and the retest that proved it.

### Key Entities

- **First-run state**: the demo summary, five ordered steps (`id`, `state`, `detail`, optional
  `action`), and an optional review target. Derived, never stored.
- **Review target**: `(connection_id, repo_id, check_id)`, the check's label and severity, the
  safest action (`deep_link` | `preview` | `guidance`), its link, and `simulated`.
- **Journey report**: per-step command, substitution applied, exit status and duration, plus the
  empty-dir→useful-demo time. Produced by the runner; an artifact, not product data.

## Success Criteria *(mandatory)*

- **SC-001**: The packaged journey passes in CI on the PR's final head, running every marked
  guide block verbatim with only the two declared substitutions.
- **SC-002**: The automated empty-directory→useful-demo time is under 600 s in that run.
- **SC-003**: A demo teardown by the guide's block leaves the live volume and instance intact
  (asserted in that run).
- **SC-004**: Every first-run state in User Story 3 is covered by a hermetic test of the endpoint
  and the SPA renders each.
- **SC-005**: Zero interactive elements on the exercised screens are mouse-only (checked by
  keyboard traversal in the packaged journey and by component tests).
- **SC-006** *(owner evidence)*: A first-time tester reaches a useful demo in ≤ 10 minutes using
  only the published guide; a real onboarding is timed with external delays recorded separately.

## Assumptions

- Testers have Docker Engine with the Compose v2 plugin ≥ 2.24 (for `--wait` and top-level
  `name:`), `curl` and `openssl` on Linux or macOS; Windows users run under WSL 2.
- The published guide is read at the release tag matching the image; until the next release,
  the files under `deploy/quickstart/` exist only on `main` (the release itself is owner-held,
  #216).
- The root `/health` is liveness only (`{"status":"ok"}`, what the container health check asks);
  `/api/v1/health` reports `degraded` when a connection is stale. The guide's health step uses the
  first and names the second.
