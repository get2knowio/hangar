# Quickstart: verifying spec 014

The operator-facing guide is `docs/quickstart.md`. This file is how a reviewer verifies the spec.

## Hermetic (no Docker)

```bash
cd backend && pytest tests/unit/test_quickstart_files.py tests/unit/test_settings_trace.py \
  tests/unit/test_journey_runner.py tests/integration/test_first_run.py
cd ../frontend && npm test -- first-run a11y-shell demo-banner
```

## Packaged (Docker + Node, as CI does)

```bash
docker build -f deploy/Dockerfile -t hangar:journey .
(cd frontend && npm ci && npx playwright install --with-deps chromium)
python3 scripts/quickstart/run_journey.py --image hangar:journey --report-dir journey-report
```

Expect `JOURNEY PASS` per step, `demo_useful_seconds < 600` and `result: pass` in
`journey-report/journey-report.json`. The CI job "First-run journey (packaged)" runs the same.

## Owner evidence

`contracts/timed-run-record.md` — the timed first-time run and real onboarding (one issue).
