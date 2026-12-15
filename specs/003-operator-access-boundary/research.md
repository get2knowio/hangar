# Research: Operator Access Boundary and Stored-Credential Protection

Grounding: every anchor below was read at `main` 0f173cd on 2026-12-15.

## Verified findings (from the spec 002 readiness review)

| Finding | Anchor | Verified | Ruling |
|---|---|---|---|
| Startup error names only legacy `HANGAR_FORWARD_AUTH` | `config.py` `validate_startup`, first `raise` | Yes | Rewrite to name `HANGAR_ACCESS_MODE` (FR-002) |
| Default CIDR 172.16.0.0/12 contains the Docker bridge gateway | `deploy/docker-compose.example.yml` (`HANGAR_TRUSTED_PROXY_CIDR` default), `.env.example` | Yes by address arithmetic (172.17.0.1 ∈ 172.16.0.0/12); a host process reaching a published port arrives from the gateway | Drop the default; warn on broad CIDR without secret (FR-007) |
| Public-bind gate reads `settings.host`, container binds 0.0.0.0 | `config.py` `binds_public`; `deploy/Dockerfile` `CMD` | Yes | Launcher (D3) |
| `_coerce_fernet_key` accepts any string | `persistence/crypto.py` | Yes | Classify keys (D5) |
| OIDC session key reuses `HANGAR_SECRET_KEY` | `config.py` `effective_session_secret` | Yes | Dedicated secret required (D4) |
| Empty allowlist admits every identity | `auth/oidc.py` `is_admitted`; `forward_auth.py` `allowed` check | Yes (both modes) | Allowlist required (D2) |
| #205: credential-less read-only connection served by DemoProvider | `services/connections.py` `add_connection`; `providers/registry.py` `provider_for` | Yes | `is_demo` marker (D6) |
| Session without `exp` admitted | `forward_auth.py` (`exp is not None and …`) | Yes (new finding) | Require `exp` (FR-009) |
| Logout redirect not URL-encoded | `oidc_routes.py` `auth_logout` | Yes (new finding) | `urlencode` |
| Undecryptable credential → 500 | `crypto.decrypt` raises `CredentialEncryptionError`; no handler in `main.py` | Yes (new finding) | 409 handler + sync guard (FR-022) |
| Unreadable per-connection webhook secret → 500 | `connections.webhook_secret_for` | Yes (new finding) | 503, no fallback (FR-021) |
| Legacy and canonical selectors in `.env.example` disagree with example compose | `.env.example` `HANGAR_FORWARD_AUTH=enabled`; compose `HANGAR_ACCESS_MODE:-disabled`; production compose uses `env_file` | Yes | Ambiguity refused (D1); `.env.example` sets the canonical selector |

## Decisions

**D1 — Selector precedence.** Canonical wins; agreeing legacy value warns; disagreeing refuses;
unknown legacy value refuses; empty string is unset. Alternative (silently prefer canonical)
rejected: the `.env.example`/compose mismatch shows operators cannot see which one won.

**D2 — Allowlist required in protected modes.** Single-operator product; "a second identity is
denied" is an acceptance criterion. Alternative: an `ALLOW_ANY_AUTHENTICATED` knob — rejected
as a gate-weakening setting with no single-operator use case.

**D3 — Launcher.** `python -m hangar` calls `uvicorn.run("hangar.main:app", host, port)` with
uvicorn's default proxy-header behavior unchanged (only 127.0.0.1 trusted for
`X-Forwarded-*`, so forward-auth peer checks see the real peer). Image: `ENV HANGAR_HOST=0.0.0.0`,
`CMD ["python","-m","hangar"]`. Compose sets `HANGAR_ALLOW_PUBLIC_BIND=true` explicitly.
Alternative: keep uvicorn CMD and have the gate guess — rejected (the current lie).

**D4 — Dedicated session secret.** ≥32 chars, ≠ `HANGAR_SECRET_KEY`. Non-OIDC modes keep an
ephemeral random session key (they write only the transient GitHub-App-flow state).

**D5 — Key classification.** `fernet` (valid Fernet key, used verbatim), `derived` (≥32-char
other secret, SHA-256 fold kept for compatibility, warning), `unusable` (set, neither →
refuse start), `missing` (unset → start; storage refused 409). Previous key accepted in any
non-empty form (decrypt-only). MultiFernet for decrypt; `rotate` at startup re-encrypts.
A KDF (scrypt) for derived keys was rejected: it would change the derived key of every
existing install and orphan their ciphertext; the warning recommends rotating to a
generated Fernet key instead.

**D6 — Demo marker.** Migration `a7c3e9d1b2f4` adds `connections.is_demo BOOLEAN NOT NULL
DEFAULT false` and backfills `true` where `credential_ciphertext IS NULL` (those rows have
only ever been served by the simulator). Seed sets it. `provider_for` returns DemoProvider
only for `is_demo`; a live row without a credential raises `CredentialMissingError`.

**D7 — Posture.** One builder (`auth/posture.py`) used by `GET /api/v1/access`, startup
warnings and the SPA. Ignored-settings table: `disabled` ignores forward-auth allowlist/proxy
trust and OIDC allowlist/client settings; `forward-auth` ignores OIDC allowlist/client and
session secret; `oidc` ignores forward-auth allowlist and proxy trust. Only *configured*
settings are listed.

**D8 — Redaction.** A structlog processor replaces any configured secret value (≥8 chars) and
any plaintext passed through `crypto.decrypt`/`encrypt` (bounded registry) in every string
field with `[redacted]`. Defense in depth; call sites still avoid logging secrets.

**D9 — Compose trace.** Both Compose files use `env_file` (example: `required: false`) so every
documented `.env` setting reaches the container; explicit `environment:` entries keep only
evaluation defaults (`HANGAR_ACCESS_MODE`, `HANGAR_ALLOW_PUBLIC_BIND`, `HANGAR_SEED_DEMO_DATA`).
The hermetic trace test derives the variable set from `Settings` (plus
`HANGAR_SECRET_KEY_PREVIOUS`) and checks `.env.example`, CONTRIBUTING and both Compose files.

**D10 — Packaged acceptance.** `deploy/acceptance/run.sh` drives the built image with
`docker run`; the proxy is simulated by the proxy-secret header (the same proof a real proxy
sends), so no Traefik/IdP is required. OIDC packaged acceptance needs a real IdP and is left
as a documented manual procedure in `quickstart.md`.

## Out of scope / deferred

- A per-connection "credential rejected by provider" status (upstream revocation) — tracked
  as a follow-up issue.
- Packaged OIDC acceptance against a real IdP — owner procedure, ledger gap.
