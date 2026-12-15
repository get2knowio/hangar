# Quickstart: Verifiable Release Image

## Hermetic (any machine)
```bash
cd backend
export HANGAR_FORWARD_AUTH=disabled HANGAR_SECRET_KEY=$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')
pytest tests/unit/test_release_promotion.py tests/unit/test_release_workflow.py \
       tests/unit/test_vuln_triage.py tests/unit/test_release_record.py \
       tests/unit/test_version_consistency.py tests/unit/test_contract_consistency.py
ruff check ../scripts
cd .. && python scripts/release/promotion.py classify --tag v0.4.0-rc.1
python scripts/release/vuln_triage.py check
actionlint .github/workflows/*.yml          # pip install actionlint-py shellcheck-py
shellcheck scripts/release/smoke_image.sh
```

## Needs Docker (owner machine or Actions)
```bash
docker build -f deploy/Dockerfile -t hangar:local .
scripts/release/smoke_image.sh --image hangar:local --platform linux/amd64 --no-pull \
  --expect-version "$(python -c 'import tomllib;print(tomllib.load(open("backend/pyproject.toml","rb"))["project"]["version"])')"
```

## Needs Actions (owner)
1. Rehearsal: Actions → Release → Run workflow (branch `main`), `inject_gate_failure=false` → every gate green, `decide` prints the plan, nothing is published.
2. Rehearsal with `inject_gate_failure=true` → `smoke` fails, `decide`/`sign`/`publish` are skipped; record the run URL in the ledger (REL-GATE-BLOCKS).
3. Release: push `vX.Y.Z` on a main commit whose package versions equal `X.Y.Z`. Then follow `docs/release/image-verification.md` to verify and record evidence.
