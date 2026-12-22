# Quickstart: verify check applicability (spec 018)

Hermetic; no real provider. Run from `backend/` with the usual env
(`HANGAR_ACCESS_MODE=disabled`, a Fernet `HANGAR_SECRET_KEY`).

## 1. Domain: rules, precedence, arithmetic

```bash
pytest tests/unit/test_applicability.py tests/unit/test_determinations.py tests/unit/test_check_eval.py -q
```

Expect: a repo with `traits = {has_dockerfile: no}` reads `pinned_deps` → `not_applicable`; with
`has_dockerfile: undetermined` → `unknown / applicability_undetermined`; with a suppression →
`suppressed`; with an override `applies` → the detector's result; `denominator = enabled −
suppressed − not_applicable`; a legacy snapshot (`traits = None`) → `awaiting_evaluation`.

## 2. Facts from the reads the sync already makes — and no new request

```bash
pytest tests/integration/test_check_applicability.py tests/integration/test_tree_reads.py \
       tests/integration/test_request_measurement.py tests/integration/test_sync_request_budget.py \
       tests/integration/test_gitea_interrogate.py -q
```

Expect: per-endpoint request counts identical to `main` (the locked numbers are not edited); a
docs-only fixture repo gets 7 `not_applicable` findings with evidence; a truncated tree without
`Dockerfile` plus a forbidden direct read → `has_dockerfile` undetermined; a forbidden
`releases/latest` → `publishes_releases` undetermined; a repo-body 304 carries `org_owned` forward.

## 3. Three surfaces agree; overrides; history

```bash
pytest tests/integration/test_explainable_scores.py tests/integration/test_applicability_overrides.py -q
```

Expect: Overview, Scorecard and Repo Detail report the same hand-calculated figure for the
extended fixture (now with not-applicable checks); preview → apply on two repos matches; blank
reason → 422; `applies` on a rule-less check → 422 `no_rule`; one `score_set_events` row per repo;
same-named repos on two connections are independent; clear restores the derived decision.

## 4. Remediation & agents

```bash
pytest tests/integration/test_bulk_remediation.py tests/integration/test_bulk_execution.py \
       tests/integration/test_agent_findings.py tests/integration/test_remediation_pr_first.py -q
```

Expect: bulk exclusion `not_applicable`; remediate → 409 `not_applicable`, no audit row; agent
finding `status: not_applicable` with evidence.

## 5. Upgrade

```bash
pytest tests/integration/test_upgrade_from_release.py tests/integration/test_container_migrations.py -q
```

Expect: legacy rows read `awaiting_evaluation` until a sync; no override exists; exactly one
`Applicability rules introduced…` event on an install with a policy, none on a fresh install.

## 6. Contract, frontend, docs, ledger

```bash
cd ../frontend && npm run gen:api && git diff --exit-code src/lib/api-types.ts  # after contract edit: regenerated + committed
npm test -- applicability status explainable-scores catalog-preview && npm run lint && npm run build
cd .. && python scripts/check_inventory.py check && python scripts/release_ledger.py check
cd backend && ruff check src tests && ruff format --check && mypy && pytest -q
```

## 7. Manual (demo connection, optional)

`HANGAR_SEED_DEMO_DATA=true uvicorn hangar.main:app` → a demo repo without a Dockerfile shows
*Docker base images pinned · Not applicable* with evidence; *Repository facts* lists five facts;
the catalog shows *Applies to: Repositories with a Dockerfile at the root · N not applicable*;
*Overrides…* on `pinned_deps` with two repos selected previews, then applies, and Score history
shows two entries.
