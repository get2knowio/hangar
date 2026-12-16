# Contract: the executable guide and the packaged journey

## Guide markers (`docs/quickstart.md`)

A runnable block is a fenced `sh` block immediately preceded by a marker line:

```text
<!-- journey:<step> -->
```

Required steps, in document order (a hermetic test enforces presence and order; the runner's
execution order is below):

| Step | What the block does |
|---|---|
| `fetch` | sets `HANGAR_VERSION`, downloads `compose.yaml` and `demo.compose.yaml` from the tag |
| `demo-up` | `docker compose -f demo.compose.yaml up -d --wait` |
| `leave-demo` | `docker compose -f demo.compose.yaml down -v` |
| `env` | writes `.env` (access mode + generated key) |
| `up` | `docker compose up -d --wait` |
| `health` | `curl -fsS http://127.0.0.1:8000/health` |
| `restart` | `docker compose restart` + wait |

Blocks without a marker are illustrative (e.g. protected-mode `.env` lines) and never run.

## Runner (`scripts/quickstart/run_journey.py`)

```text
run_journey.py --image REF [--report-dir DIR] [--keep] [--skip-ui]
```

1. Creates an empty temporary directory; every block runs there with `bash -euo pipefail`, in
   one shell session per block, inheriting only the environment below.
2. Substitutions (printed in the report, nothing else is altered):
   - **S1** in the `fetch` block: `https://raw.githubusercontent.com/get2knowio/hangar/v${HANGAR_VERSION}/`
     → `file://<checkout>/` (the tag does not exist before release).
   - **S2** `HANGAR_IMAGE=<REF>` exported to every block (the Compose files honour it).
3. Order: `fetch` → `demo-up` → Playwright project `demo` → `env` → `up` → `health` →
   Playwright project `live` → `restart` → Playwright project `restart` → `leave-demo` →
   verification (demo volume absent, `hangar_data` present, live `/api/v1/health` answers with the guide's access mode and the
   connection added in the `live` phase) → cleanup
   (`docker compose down -v` for both projects; not part of the guide's instructions).
4. Fails (non-zero) on any block exit, any Playwright failure, the verification, or an
   empty-dir→demo-useful time ≥ 600 s.
5. Writes `journey-report.json`:

```json
{"result": "pass|fail", "image": "…", "substitutions": ["S1 …", "S2 …"],
 "steps": [{"step": "fetch", "seconds": 0.4, "exit": 0}],
 "demo_useful_seconds": 41.2, "failed_step": null, "finished_at": "…"}
```

## Playwright journey (`frontend/tests/journey/`, `playwright.journey.config.ts`)

Projects select by env `HANGAR_JOURNEY_PHASE` (`demo`, `live`, `restart`); base URLs
`HANGAR_JOURNEY_DEMO_URL` (default `http://127.0.0.1:8001`) and `HANGAR_JOURNEY_LIVE_URL`
(default `http://127.0.0.1:8000`).

- `demo`: banner on every screen; guide target reachable in one click; the target's action is
  labelled simulated; deep link reload.
- `live`: empty state + five steps in text; Tab reaches the skip link first with a visible
  focus ring; sidebar keyboard navigation with `aria-current`; 360 px viewport has no document
  overflow; scorecard zero results; a connection to an unreachable enterprise host (created
  through the API — the connection UI belongs to spec 013) shows a provider error in the guide
  and "Retry sync" queues another attempt; deep link reload.
- `restart`: the connection created in `live` is still listed; a deep link loads after reload.
