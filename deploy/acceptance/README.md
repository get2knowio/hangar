# Packaged acceptance: operator access boundary

`run.sh` checks a **built image** against the access and credential promises (spec 003,
FR-025). It needs Docker and nothing else: the reverse proxy is simulated with the
`X-Hangar-Proxy-Secret` header, which is exactly the proof a real proxy sends.

```bash
docker build -f deploy/Dockerfile -t hangar:acceptance .
HANGAR_ACCEPTANCE_IMAGE=hangar:acceptance deploy/acceptance/run.sh
# optional: HANGAR_ACCEPTANCE_PORT=18103 (published on 127.0.0.1 only)
```

| Scenario | Expected |
|---|---|
| No access mode / ambiguous selectors / forward-auth without trust or allowed user / incomplete oidc / unacknowledged container bind | container exits non-zero, log names the variable |
| forward-auth: proxy-proven `alice` | 200, `/api/v1/me` actor is `alice` |
| proxy-proven `bob` (second identity) | 403 |
| `Remote-User: alice` without the proxy secret (forged) | 403 |
| anonymous / second identity `POST /api/v1/providers` | 401/403, nothing written |
| `alice` `POST /api/v1/providers` with a credential | 201 |
| connection without a credential (#205) | 400 |
| key, proxy secret, token, webhook secret in responses, `/api/v1/access` (the support export) and `docker logs` | absent |
| token and webhook secret in the SQLite file | absent (ciphertext only) |
| no `HANGAR_SECRET_KEY`: store a credential | 409; posture `can_store: false` |
| `disabled` mode | posture `evaluation: true`; startup log warns of no access control |

OIDC needs a real identity provider and is a manual procedure:
[`specs/003-operator-access-boundary/quickstart.md`](../../specs/003-operator-access-boundary/quickstart.md#packaged-oidc-owner-needs-a-real-idp).

Record a run in `docs/release/ledger.toml` as `packaged` evidence with the image digest, then
`python scripts/release_ledger.py render --write && python scripts/release_ledger.py check`.
The hermetic twin of these scenarios is `backend/tests/integration/test_access_acceptance.py`.
