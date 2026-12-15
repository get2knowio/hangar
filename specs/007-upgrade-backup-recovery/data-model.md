# Data Model: Rehearsed Upgrade, Backup and Recovery

No database schema change and no new migration. The entities below are files, settings and reports.

## Persistent state inventory (what a backup must carry)

| Item | Where | In the SQLite backup? | Protected by | Lost without it |
|---|---|---|---|---|
| `connections` (label, provider type, scope, base URL, owner, allowlist = repo selection, capabilities, `is_demo`, last sync) | `/data/hangar.db` | yes | volume access | the fleet definition |
| `connections.credential_ciphertext`, `webhook_secret_ciphertext` | `/data/hangar.db` | yes, encrypted | `HANGAR_SECRET_KEY` | usable credentials (unrecoverable without the key) |
| `github_app_registrations` (`private_key_ciphertext`, `webhook_secret_ciphertext`, `client_secret_ciphertext`) | `/data/hangar.db` | yes, encrypted | `HANGAR_SECRET_KEY` | the App's private key etc. (unrecoverable without the key; re-create or re-download from the provider) |
| `repos` (cached snapshots: findings, unknown reasons, suppressions, captured PRs, licence) | `/data/hangar.db` | yes | — | re-derivable by a fresh sync (cost: API quota, time) |
| `remediations` (pending/open Hangar PRs, idempotency keys) | `/data/hangar.db` | yes | — | idempotency (a retry could open a duplicate PR) and the pending view |
| `audit_log` | `/data/hangar.db` | yes | — | the audit trail (unrecoverable) |
| `policy` | `/data/hangar.db` | yes | — | the operator's policy edits |
| `alembic_version` | `/data/hangar.db` | yes | — | schema identity (pre-Alembic when absent) |
| `HANGAR_SECRET_KEY` (+ `_PREVIOUS`) | operator secret store / `deploy/.env` | **never** | stored apart from backups | see the two encrypted rows above |
| `HANGAR_SESSION_SECRET`, `HANGAR_OIDC_CLIENT_SECRET`, `HANGAR_TRUSTED_PROXY_SECRET`, `HANGAR_WEBHOOK_SECRET` | `deploy/.env` | never | secret store | sessions (re-login), IdP login, proxy trust, global webhook verification — all re-creatable |
| `deploy/.env` (all other settings) | host | never | host backup | configuration (re-creatable from the runbook) |
| `HANGAR_OIDC_CA_BUNDLE` file | host path mounted into the container | never | host backup | OIDC TLS to a private CA |
| External callback settings | provider side (webhook URLs → `/api/v1/webhooks/{connection_id}`, App callback/setup URLs), IdP (redirect URL), DNS/Traefik | never | provider/IdP config | provider events and logins reach the wrong host |

## Backup manifest (`<backup>.json`)

| Field | Type | Meaning |
|---|---|---|
| `format` | string | `hangar-backup/1` |
| `created_at` | string | UTC ISO-8601 |
| `source` | string | source database path |
| `file` | string | backup file name |
| `bytes` | int | size |
| `sha256` | string | hex digest of the backup file |
| `schema_revision` | string \| null | `alembic_version.version_num`, or null for a pre-Alembic database |
| `counts` | object | `{table: rows}` for every user table |
| `integrity` | string | `ok` (result of `PRAGMA integrity_check`) |
| `contains_secrets` | string | fixed note: encrypted credentials present; the key is not |

## Pre-migration backup

`<db dir>/backups/hangar-pre-migration-<from>-<YYYYMMDDTHHMMSSZ>.db`, where `<from>` is the current revision or `pre-alembic`. Integrity-checked. Not pruned automatically.

## Isolation setting

`HANGAR_ISOLATE_PROVIDERS`: `true|false|1|0|yes|no|on|off` (case-insensitive), empty = unset = false; anything else refuses startup.

## Rehearsal report (`rehearsal-report.json`)

```json
{
  "result": "pass|fail",
  "image": "hangar:rehearsal", "previous": "ghcr.io/...@sha256:...",
  "platform": "linux/amd64", "revision": "<git sha>",
  "started_at": "...", "finished_at": "...",
  "scenarios": [
    {"name": "upgrade-1", "result": "pass", "elapsed_seconds": 12.3,
     "signals": ["schema.migrate.backup", "schema.migrate.legacy_reconcile"],
     "details": {"counts": {"connections": 4}}}
  ]
}
```
