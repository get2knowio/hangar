# Quickstart: verifying the operator access boundary

## Hermetic (runs in CI)

```bash
cd backend
pytest tests/unit/test_startup_gate.py tests/unit/test_crypto_keys.py \
       tests/unit/test_settings_trace.py tests/unit/test_log_redaction.py \
       tests/integration/test_access_acceptance.py tests/integration/test_demo_live_separation.py \
       tests/integration/test_credential_lifecycle.py tests/integration/test_access_posture.py
```

`test_access_acceptance.py` mirrors the packaged scenarios under TestClient: intended identity
succeeds, second identity denied, forged header denied, protected change refused without an
authorized identity, and a secret scan over every GET response, the posture export and the
captured logs.

## Packaged (owner, needs Docker)

```bash
docker build -f deploy/Dockerfile -t hangar:acceptance .
HANGAR_ACCEPTANCE_IMAGE=hangar:acceptance deploy/acceptance/run.sh
```

The script prints one `PASS`/`FAIL` line per scenario and exits non-zero on any failure.
Record the run in `docs/release/ledger.toml` as `packaged` evidence with the image digest
(`docker image inspect --format '{{index .RepoDigests 0}}'` after pushing, or the local
image id when promoting a candidate) against claims `SC-007`, `README-FAILCLOSED-STARTUP`,
`README-ACCESS-MODES`, `README-CREDENTIAL-FAILCLOSED`, `README-ENCRYPTION-AT-REST`.

## Packaged OIDC (owner, needs a real IdP)

1. Register a confidential client at the IdP with redirect `https://<host>/auth/callback`
   and create two users, `operator` (allowed) and `other` (not allowed).
2. In `deploy/.env`: `HANGAR_ACCESS_MODE=oidc`, issuer/client id/secret,
   `HANGAR_OIDC_ALLOWED_USERS=<operator email>`, a 32+ character `HANGAR_SESSION_SECRET`,
   `HANGAR_OIDC_REDIRECT_URL`, and `HANGAR_OIDC_CA_BUNDLE` if the IdP uses a private CA.
3. `docker compose -f deploy/docker-compose.example.yml up -d`.
4. Log in as `operator` → dashboard loads; `GET /api/v1/access` shows `mode: oidc`.
5. Log out, log in as `other` → 403, no session cookie.
6. Remove `operator` from the allowlist, restart → the existing cookie gets 401.
7. `docker logs hangar | grep -F "<client secret>"` → no output.

## Rotating the encryption key

```bash
# deploy/.env
HANGAR_SECRET_KEY_PREVIOUS=<old key>
HANGAR_SECRET_KEY=<new Fernet key>
```

Restart; the log shows `crypto.rotated` with counts. Remove `HANGAR_SECRET_KEY_PREVIOUS`
after confirming `GET /api/v1/access` reports `credentials.unreadable == 0`.
