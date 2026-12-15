# Data Model: Operator Access Boundary

## Connection (table `connections`) — changed

| Field | Type | Change | Rule |
|---|---|---|---|
| `is_demo` | bool, not null, default false | NEW (migration `a7c3e9d1b2f4`) | Set only by the seed. Backfilled `true` for rows with no credential ciphertext. |
| `credential_ciphertext` | bytes? | unchanged | Required for every live row created after this change. Never present on a demo row. |
| `webhook_secret_ciphertext` | bytes? | unchanged | Replaceable / clearable via `PUT …/credential`. |

Domain `ProviderConnection` gains `is_demo: bool`.

### Derived: `credential_status`

| Value | When |
|---|---|
| `demo` | `is_demo` |
| `missing` | live, no credential ciphertext |
| `unreadable` | live, ciphertext does not decrypt with current or previous key (or no key configured) |
| `ok` | live, decrypts |

Routing: `demo` → DemoProvider; `ok` → registered adapter; `missing`/`unreadable` → refuse
(`CredentialMissingError` / `CredentialUnreadableError`, both safe messages, no ciphertext).

## Key status (derived from settings)

| Field | Values |
|---|---|
| `status` | `missing` \| `fernet` \| `derived` \| `unusable` |
| `previous_configured` | bool |
| `can_store` | true iff status ∈ {fernet, derived} |

## Access posture (derived, not persisted)

See `contracts/access-posture.md`.

## OIDC session (signed cookie) — changed contents

| Key | Rule |
|---|---|
| `actor` | required |
| `exp` | required (epoch seconds); absent ⇒ 401 |
| `sub` | optional; used for allowlist re-check |
| `groups` | NEW; lower-cased group claims captured at login; used for allowlist re-check |

## Settings — added

| Env | Default | Purpose |
|---|---|---|
| `HANGAR_SECRET_KEY_PREVIOUS` | unset | Decrypt-only previous key for rotation |

Settings removed: none. `effective_session_secret` no longer falls back to `HANGAR_SECRET_KEY`.
