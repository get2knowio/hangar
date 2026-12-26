# Operations: backup, upgrade and recovery

This is the operator runbook for keeping a Hangar instance recoverable. Every procedure here
is rehearsed on each pull request against the real images by the
`Upgrade & recovery rehearsal` job in `.github/workflows/image.yml`
(`scripts/ops/rehearse.py`, spec 007), once from each starting release in
`deploy/upgrade-starts.json` (v0.3.11, pre-Alembic; v0.4.0, the first Alembic-managed
release; and v0.5.0, the first past spec 018's applicability migration) on each platform. Each leg uploads its report as the `rehearsal-<release>-<platform>`
artifact.

| Read this | When |
|---|---|
| [backup-restore.md](backup-restore.md) | taking a backup, verifying it, restoring it |
| [upgrade-rollback.md](upgrade-rollback.md) | moving to a new image, and going back |
| [recovery-drill.md](recovery-drill.md) | rehearsing a restore without touching production providers; recovery on a replacement host |
| [failure-signals.md](failure-signals.md) | a start failed: what the log says, what changed, whether a retry is safe; measured timings |

**Supported database: SQLite** (the `hangar-data` volume, `/data/hangar.db`). Postgres is not
claimed. The release ledger classifies it as experimental (decision `DEC-2026-12-15`) and none
of these procedures has been rehearsed against it. If you run Postgres anyway, back it up with
`pg_dump` and test the restore yourself. The automatic pre-migration backup described below is
SQLite-only.

## A new SQLite volume

Before the first start:

- generate `HANGAR_SECRET_KEY` (`python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`);
- store it in your secret store, **not** only in `deploy/.env` on the same host;
- set the access mode.

The first start on an empty `hangar-data` volume creates `/data/hangar.db` at the current
schema. It logs `schema.migrate.fresh` and then `schema.migrate.complete`, and takes no
pre-migration backup because there is nothing to protect yet. Once you have connected
providers, take a first backup ([backup-restore.md](backup-restore.md)) and schedule one, for
example daily with `scripts/ops/backup.sh` from cron. Back up the key once, separately, and
again whenever you rotate it (keep `HANGAR_SECRET_KEY_PREVIOUS` until rotation has re-encrypted
everything).

## What has to survive: the persistent state inventory

| Item | Where it lives | In the backup? | Lost without it |
|---|---|---|---|
| Connections: provider, scope, base URL, repo selection (allowlist), capabilities, demo flag | `/data/hangar.db` | yes | the fleet definition |
| Connection credentials and webhook secrets | `/data/hangar.db`, **encrypted** | yes (ciphertext) | unrecoverable without `HANGAR_SECRET_KEY` |
| GitHub App registration: private key, webhook secret, client secret | `/data/hangar.db`, **encrypted** | yes (ciphertext) | unrecoverable without `HANGAR_SECRET_KEY` |
| Cached findings, unknown reasons, suppressions, captured PRs | `/data/hangar.db` (`repos`) | yes | suppressions are operator decisions; findings are re-derivable by a sync (quota, time) |
| Pending Hangar PRs and idempotency keys | `/data/hangar.db` (`remediations`) | yes | the pending view; a retried remediation could open a duplicate PR |
| Audit trail | `/data/hangar.db` (`audit_log`) | yes | unrecoverable |
| Check policy | `/data/hangar.db` (`policy`) | yes | your policy edits |
| Schema revision | `/data/hangar.db` (`alembic_version`; absent on v0.3.11 and earlier) | yes | — |
| `HANGAR_SECRET_KEY` (and `HANGAR_SECRET_KEY_PREVIOUS` during a rotation) | your secret store | **never** | every encrypted item above |
| `HANGAR_SESSION_SECRET`, `HANGAR_OIDC_CLIENT_SECRET`, `HANGAR_TRUSTED_PROXY_SECRET`, `HANGAR_WEBHOOK_SECRET` | your secret store / `deploy/.env` | never | re-creatable: sessions log in again, the IdP and proxy are re-configured |
| `deploy/.env` (every other setting) | the host | never | re-creatable from `deploy/.env.example` and this runbook |
| `HANGAR_OIDC_CA_BUNDLE` file | a host path mounted into the container | never | OIDC login against a private CA |
| Callback settings | provider side: webhook URLs `…/api/v1/webhooks/{connection_id}`, GitHub App callback/setup URLs; IdP redirect URL; DNS and the reverse proxy | never | provider events and logins reach the old host |

Store the key **apart from** the backups. A backup is useless without its key. A backup stored
with its key gives anyone who reads it every provider credential.

## Without the key

If `HANGAR_SECRET_KEY` is lost, the database still opens. Connections, findings, suppressions,
pending PRs, policy and the audit trail remain readable. What is gone for good is every
**encrypted** value: connection tokens, per-connection webhook secrets and the GitHub App's
private key, webhook and client secrets. Hangar starts, logs `startup.credentials_unreadable`
with the count, shows the connections as unreadable in the access panel and refuses live
provider actions for them. It never overwrites the ciphertext, so finding the right key later
still works. Without the key, recovery means re-entering each connection's credential (or
re-creating the GitHub App) under a new key.

## A GitHub App outlives its database

The GitHub App the one-click flow creates lives **on GitHub**, not in Hangar. Hangar holds only
its registration and private key. If the database is wiped without a backup, its key is lost, or
an install is deleted outright, the App stays on GitHub, still installed on your accounts, with
its name still taken (GitHub App names are unique across a GitHub host). A new install does not
know about it. Either reuse it with **Use an existing Hangar App** (generate a new private key on
the App's settings page and give it to Hangar), or delete it on GitHub (the App's settings →
Advanced → *Delete GitHub App*) and connect from scratch. See
[When a GitHub App already exists](../connecting.md#when-a-github-app-already-exists).

## When writes and sync must stop

| Operation | Stop Hangar? | Why |
|---|---|---|
| Backup (`backup.sh`) | **no** | SQLite's online backup API copies a consistent snapshot while Hangar runs |
| Restore (`restore.sh`) | **yes**: `restore.sh` refuses while any running container uses the volume | a live writer would race the restore |
| Upgrade | Compose stops the old container when it starts the new one; take a backup first | the migration runs at startup before anything is served; it writes its own pre-migration backup |
| Moving to a replacement host | **yes**: stop the old instance **before** the final backup | writes after the backup are lost; two instances syncing and remediating the same repos can open duplicate PRs |
| A drill from a production backup | the production instance keeps running | the drill instance runs with `HANGAR_ISOLATE_PROVIDERS=true` and no route for provider callbacks ([recovery-drill.md](recovery-drill.md)) |
