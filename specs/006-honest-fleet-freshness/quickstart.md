# Quickstart: verify Honest Fleet Freshness (spec 006)

All commands from the repository root unless noted. Backend env:

```bash
export HANGAR_ACCESS_MODE=disabled
export HANGAR_SECRET_KEY=$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')
```

## A. Freshness, outage and reconciliation (respx, hermetic)

```bash
cd backend
pytest tests/integration/test_sync_freshness.py tests/integration/test_discovery_reconcile.py -q
```

Expect: snapshots unchanged on discovery failure, credential failure and quota exhaustion; `last_sync_at` advances only on `ok`; one bad repo yields `partial` with that repo `sync_error`; pagination discovers every page; deletion, archive and rename reconcile on a complete listing; a failed page or the cap prunes nothing.

## B. Webhooks

```bash
pytest tests/integration/test_webhook_ordering.py -q
```

Expect: duplicates and reordered deliveries leave counts right; bot ≤ open; stale deliveries ignored; wrong-connection signatures 401; a poll after a missed event agrees with the provider.

## C. Budget, overlap, requests, reads

```bash
pytest tests/integration/test_sync_budget_and_overlap.py tests/integration/test_request_measurement.py tests/integration/test_reads_make_no_provider_calls.py -q -s
```

`-s` prints the measured per-cycle requests. Measured (respx-mocked GitHub, empty repos): one listing request per 100 repos plus 65 requests per interrogated repo; a full 250-repo cycle costs 16,253 requests; a second cycle's listing pages are all 304. The per-cycle budget is capped in these tests so the suite stays fast; the full-cycle figure is listing pages + N x per-repo. At 65 per repo the default budget (500) can exceed GitHub's 5,000 requests/hour; see #226.

## D. Browser timing (500 repos, 4 connections)

```bash
HANGAR_DATABASE_URL=sqlite+aiosqlite:////tmp/hangar-perf.db python scripts/perf/seed_overview_fleet.py --repos 500 --connections 4
(cd frontend && npm run build)
HANGAR_DATABASE_URL=sqlite+aiosqlite:////tmp/hangar-perf.db HANGAR_SEED_DEMO_DATA=false \
  HANGAR_STATIC_DIR=$PWD/frontend/dist uvicorn hangar.main:app --host 127.0.0.1 --port 8106 &
cd frontend && HANGAR_PERF_BASE_URL=http://127.0.0.1:8106 npx playwright test -c playwright.perf.config.ts
```

Optional: `HANGAR_PERF_CHROME=/usr/bin/google-chrome` to use a system Chrome when Playwright's browser cannot be downloaded. Expect three cold loads under 5000 ms; the timings are attached to the report and printed.

Recorded run (2026-12-15, local, source checkout): 993 / 957 / 937 ms on Linux 6.18.44, 4 x Intel Xeon @ 2.10GHz, 16 GiB RAM, Chrome for Testing 158, SQLite, 500 repos across 4 connections. CI repeats it on every pull request (`.github/workflows/overview-perf.yml`).

## E. UI

Run the dev stack, stop network to a provider (or use a connection with a broken credential), click Refresh: the Providers card shows "Last attempt … failed", "Last success …" unchanged, and coverage; the Topbar shows the oldest success and a stale chip.
