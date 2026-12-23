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

Regenerate a starting release's fixture (only when the seeding changes) from a checkout of its tag:

```bash
git worktree add --detach /tmp/v0311 v0.3.11
python scripts/ops/make_legacy_fixture.py --release v0.3.11 --previous-src /tmp/v0311/backend/src \
    --out backend/tests/fixtures/v0_3_11_seeded.sql
git worktree add --detach /tmp/v040 v0.4.0
python scripts/ops/make_legacy_fixture.py --release v0.4.0 --previous-src /tmp/v040/backend/src \
    --out backend/tests/fixtures/v0_4_0_seeded.sql
git worktree add --detach /tmp/v050 v0.5.0
python scripts/ops/make_legacy_fixture.py --release v0.5.0 --previous-src /tmp/v050/backend/src \
    --out backend/tests/fixtures/v0_5_0_seeded.sql
```

## Packaged (CI, Docker)

The `Image / Upgrade & recovery rehearsal from <release> (…, <platform>)` checks on the pull
request run, once per starting release in `deploy/upgrade-starts.json`:

```bash
python3 scripts/ops/rehearse.py --image hangar:rehearsal --from v0.3.11 \
  --previous ghcr.io/get2knowio/hangar@sha256:fd57a43e07e796d204d5b181ac712f8260f8ebbe464522b5a62708dc512c9c77 \
  --platform linux/amd64 --report-dir rehearsal-report
python3 scripts/ops/rehearse.py --image hangar:rehearsal --from v0.4.0 \
  --previous ghcr.io/get2knowio/hangar@sha256:ed89b5668749a6893bbd0f5cb6a56c7e12e04ad53ef8d51db3515f31d3f9e4c7 \
  --platform linux/amd64 --report-dir rehearsal-report-v0.4.0
python3 scripts/ops/rehearse.py --image hangar:rehearsal --from v0.5.0 \
  --previous ghcr.io/get2knowio/hangar@sha256:fa44c1f653421dfbd3b012ad270832b790c1c73b343fb210928f0a93d9902e22 \
  --platform linux/amd64 --report-dir rehearsal-report-v0.5.0
```

Download the `rehearsal-<release>-<platform>` artifact for `rehearsal-report.md` (timings, signals, counts).

On a host with Docker the same command runs locally after `docker build -f deploy/Dockerfile -t hangar:rehearsal .`.
