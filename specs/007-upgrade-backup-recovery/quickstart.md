# Quickstart: verify spec 007

## Hermetic (this container, no Docker)

```bash
cd backend
export PATH=<worktree>/.venv/bin:$PATH HANGAR_ACCESS_MODE=disabled
export HANGAR_SECRET_KEY=$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')
pytest tests/integration/test_upgrade_from_release.py tests/integration/test_startup_recovery.py \
       tests/integration/test_provider_isolation.py tests/integration/test_container_migrations.py \
       tests/unit/test_backup_tool.py
ruff check . ../scripts && mypy && pytest
```

Regenerate the v0.3.11 fixture (only when the seeding changes) from a checkout of the tag:

```bash
git worktree add --detach /tmp/v0311 v0.3.11
python scripts/ops/make_legacy_fixture.py --previous-src /tmp/v0311/backend/src \
    --out backend/tests/fixtures/v0_3_11_seeded.sql
```

## Packaged (CI, Docker)

The `Image / Upgrade & recovery rehearsal (<platform>)` check on the pull request runs:

```bash
python3 scripts/ops/rehearse.py --image hangar:rehearsal \
  --previous ghcr.io/get2knowio/hangar@sha256:fd57a43e07e796d204d5b181ac712f8260f8ebbe464522b5a62708dc512c9c77 \
  --platform linux/amd64 --report-dir rehearsal-report
```

Download the `rehearsal-<platform>` artifact for `rehearsal-report.md` (timings, signals, counts).

On a host with Docker the same command runs locally after `docker build -f deploy/Dockerfile -t hangar:rehearsal .`.
