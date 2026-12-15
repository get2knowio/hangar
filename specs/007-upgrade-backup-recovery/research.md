# Research: Rehearsed Upgrade, Backup and Recovery

Anchors verified against `main` `ebe7da9` (the prompt's links point at `5ebdb64`).

| Anchor | Verified at `ebe7da9` |
|---|---|
| Startup migration | `backend/src/hangar/persistence/db.py` `apply_migrations` (fresh / legacy / managed; orphan guard; Postgres advisory lock) |
| Alembic env | `backend/src/hangar/migrations/env.py` — async engine, `render_as_batch`, `context.begin_transaction()` |
| Head revision | `c05e7a1b9d42` (`add_repo_evaluated_checks`), 12 revisions |
| Lifespan | `backend/src/hangar/main.py` `lifespan`: `validate_startup` → `apply_migrations` → `rotate_stored_secrets` → `ensure_seed` → `sync.start()` |
| Key handling | `persistence/crypto.py` (`classify_key`, `MultiFernet`, `is_readable`), `persistence/rotation.py` |
| Credential posture | `services/connections.py` `credential_counts`, `auth/posture.py` `unreadable-credentials` warning |
| Provider seam | `providers/registry.py` `provider_for` (demo vs live, fail closed without credential) |
| Out-of-seam provider calls | `providers/github/app_flow.py` (`/api/v1/providers/github/app/*`, httpx to GitHub), `api/providers.py` `DELETE /providers/{id}` → `remove_github_app_connection` (uninstalls the installation) |
| Packaged smoke | `scripts/release/smoke_image.sh` (`--previous` upgrade step), `.github/workflows/image.yml` |
| Last release | `v0.3.11`, index `sha256:fd57a43e07e796d204d5b181ac712f8260f8ebbe464522b5a62708dc512c9c77` (`docs/release/ledger.toml` candidate) |

## R1 — v0.3.11 databases take the legacy path

`git show v0.3.11:backend/src/hangar/main.py` calls `ensure_schema()`; its migrations lived in `backend/alembic/` and were never applied at startup, so no `alembic_version` exists. Running the v0.3.11 source locally against a fresh SQLite file (demo seed on) produced 3 connections, 14 repos, 3 audit rows, 1 policy row and no `alembic_version`. Current `main` classifies that as **legacy**.

## R2 — DDL is not transactional through the sqlite3 driver

Python's `sqlite3` (legacy transaction control, used by aiosqlite) only opens a transaction before DML. `ALTER TABLE … ADD COLUMN` therefore commits on its own. SQLAlchemy documents the remedy for pysqlite/aiosqlite: set the DBAPI connection's `isolation_level = None` on connect and emit `BEGIN` from the engine's `begin` event. SQLite itself supports transactional DDL, including `ALTER TABLE` and Alembic's batch table rebuilds. **Decision**: use a dedicated migration engine (NullPool) with those two listeners for every startup migration step and in `env.py`; leave the request engine untouched.

## R3 — Stamping inside the same transaction

`alembic.command.stamp` opens its own connection through `env.py`. `MigrationContext.configure(connection).stamp(ScriptDirectory, "head")` stamps on a supplied connection, inside its transaction. **Decision**: fresh and legacy paths run create_all, reconcile, backfill, orphan guard and stamp on one connection in one transaction. Managed path keeps `command.upgrade` via `env.py` (one transaction for all pending revisions, `transaction_per_migration` default False) with the `BEGIN` listener.

## R4 — Newer revision

`command.upgrade` on a database stamped with an unknown revision raises `alembic.util.exc.CommandError: Can't locate revision identified by '…'`. **Decision**: read `alembic_version` before upgrading and compare with the packaged revision map; unknown → `SchemaMigrationError` naming the revision and the rollback procedure.

## R5 — Pre-migration backup

The sqlite3 backup API (`src.backup(dst)`) copies a consistent snapshot even with concurrent readers/writers. **Decision**: for a SQLite file DB in `legacy` state, or `managed` with current ≠ head, write `<dir>/backups/hangar-pre-migration-<from>-<UTC>.db`, run `PRAGMA integrity_check`, and refuse to migrate on any failure. Fresh databases and Postgres skip it (nothing to protect / use `pg_dump`).

## R6 — Unavailable database

Failures before any migration step — opening the file, a lock held by another writer, a refused TCP connection, DNS failure — surface from the first `engine.connect()` as `sqlalchemy.exc.OperationalError`/`DBAPIError`, `OSError` or `asyncio.TimeoutError`. **Decision**: wrap the classification connect; map these to `DatabaseUnavailableError` with a reason string and the URL rendered with `hide_password=True`. Errors once migration has begun are `SchemaMigrationError` (rolled back).

## R7 — Isolation enforcement points

`provider_for` covers sync, single and bulk remediation, merge confirmation and repo listing. Two paths bypass it: the GitHub App manifest/installation flow and connection removal (App uninstall). **Decision**: `ProviderIsolatedError` subclasses `CredentialMissingError` ("this connection cannot act"), so the existing handlers in sync, bulk remediation and the app's 409 mapping apply with no edit to spec 006's files; a small middleware refuses `/api/v1/providers/github/app/` and `DELETE /api/v1/providers/` with 409; the lifespan does not start the poller. Network-level isolation (an internal Docker network) is the documented primary control.

## R8 — Postgres

`DEC-2026-12-15` excludes Postgres (experimental, never executed). **Decision**: no Postgres rehearsal; the runbook marks it unrehearsed. The transactional migration and unavailable-DB signal apply unchanged to Postgres.

## R9 — Rehearsal placement

`image.yml` builds per platform with a GHA cache scope `image-<slug>`. A sibling `rehearsal` job rebuilding with `cache-from` only reuses those layers without racing the cache writer. **Decision**: new job in `image.yml`, matrix from `deploy/platforms.json`, previous image pinned by digest, report uploaded as an artifact. The driver is Python stdlib (JSON assertions are clearer than in Bash) and calls `backup.sh`/`restore.sh` so the documented tools are what is rehearsed.

## R10 — Seeding representative state on v0.3.11

v0.3.11's API (`/api/v1/policy` PATCH, `POST /api/v1/providers`, `PUT /api/v1/providers/{id}/repos`, `POST /api/v1/repos/{c}/{r}/checks/{k}/remediate`) creates: a policy change, a live credentialed connection (fake token, `https://github.rehearsal.invalid` so nothing real is contacted), a repo selection, a pending pull request and its audit entry (demo provider). Suppressions and captured pull requests are only written by a provider sync, which cannot run offline, so they are written into cached snapshot rows exactly as a sync would — including a same-named repo under the live connection. **Decision**: the same seeding drives both the CI rehearsal (against the real image) and the committed fixture generator (against the v0.3.11 source).

## R11 — Key in fixtures

A committed Fernet-shaped key would trip secret scanning and the ledger's L016 rule. **Decision**: the fixture uses a ≥32-character passphrase that Hangar folds with SHA-256 (`derived` key status), clearly marked as a test fixture value.
