# Quickstart: verify explainable scores

From `backend/` with the worktree venv on PATH, `HANGAR_FORWARD_AUTH=disabled`, and `HANGAR_SECRET_KEY` set:

```bash
pytest tests/unit/test_determinations.py tests/unit/test_check_inventory.py \
       tests/integration/test_explainable_scores.py tests/integration/test_hangar_json_resync.py
python ../scripts/check_inventory.py check         # docs/checks.md matches the registry
alembic upgrade head                               # applies c05e7a1b9d42
```

From `frontend/`:

```bash
npm run gen:api && npm test -- explainable-scores
```

Manual trace (demo data): start the backend with `HANGAR_SEED_DEMO_DATA=true`, then:

1. Overview → Compliance tile ("fleet avg · N measured").
2. Scorecard → a row's percentage tooltip shows numerator ÷ denominator and coverage.
3. Repo Detail → the header breakdown; each finding shows its determination; "catalog" opens `/catalog#check-<id>`.
4. Catalog → the per-provider observations for that check.

Regenerate artifacts after a catalog or observation change:

```bash
python ../scripts/check_inventory.py render --write
python tests/integration/test_explainable_scores.py --write-golden   # only if the fixture changed by intent
```
