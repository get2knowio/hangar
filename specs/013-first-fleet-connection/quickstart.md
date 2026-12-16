# Quickstart: verify spec 013

```bash
cd backend && export HANGAR_ACCESS_MODE=disabled HANGAR_SECRET_KEY=$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')
pytest tests/integration/test_first_connection.py tests/integration/test_github_app_flow.py \
       tests/integration/test_repo_allowlist.py tests/unit/test_connection_permissions.py
cd ../frontend && npm test -- providers
```

Real-provider path runs: `docs/connecting.md` §Qualifying a path (owner).
Real Gitea 1.24 in CI: `.github/workflows/gitea-live.yml`.
