# Contract: startup signals and refusals

Structured JSON log events (structlog, stdout). None carries a secret; database URLs are rendered with the password hidden.

| Event | Level | When | Exit | Fields |
|---|---|---|---|---|
| `startup.database_unavailable` | error | the first connection/classification fails (cannot open, locked, refused, DNS, timeout) | non-zero (uvicorn lifespan failure) | `reason`, `database` (password hidden), `action` |
| `startup.migration_failed` | error | any migration step fails, the pre-migration backup cannot be written, the orphan guard refuses, or the database is at an unknown revision | non-zero | `reason`, `action` |
| `schema.migrate.backup` | info | a pre-migration backup was written | — | `path`, `from_revision` |
| `schema.migrate.fresh` / `.legacy_reconcile` / `.upgrade` / `.current` / `.complete` | info | migration path taken | — | `state`, `from_revision`, `to_revision` |
| `startup.credentials_unreadable` | warning | after migrations, ≥1 live connection's stored credential does not decrypt | continues | `count`, `action` |
| `startup.provider_isolation` | warning | `HANGAR_ISOLATE_PROVIDERS=true` | continues | `action` |

## Refusals (HTTP)

With isolation on:

| Request | Response |
|---|---|
| any call through `provider_for` for a live connection (sync, remediate, merge, list repos, bulk) | 409 `{detail}` naming `HANGAR_ISOLATE_PROVIDERS` (bulk: per-target failure entry) |
| `* /api/v1/providers/github/app/*` | 409 |
| `DELETE /api/v1/providers/{id}` | 409 |

`GET /api/v1/access` → `warnings[]` includes `{code: "provider-isolation", …}` (new enum value in the OpenAPI `AccessWarning.code`).
