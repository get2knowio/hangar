# Upgrade and rollback

The newest release is **v0.5.4**
(`ghcr.io/get2knowio/hangar@sha256:3235d2e25fc6972c51ec8eb9e8a26b73ea684c30a9531f869f87fdcb71b2655c`),
at Alembic revision `a7d3e9b1c5f2` (the `install_settings` table), which is also the packaged head;
v0.5.3 is at the same revision, since v0.5.4 adds no migration, and v0.5.1 and v0.5.2 are at
`c6d2a8e4f1b7` (catalog v3), one revision below it. CI rehearses
the upgrade from **all three** starting points in `deploy/upgrade-starts.json`: every pull
request upgrades from each to the PR's image, on each platform.

| Start | Image | Database | What the upgrade does |
|---|---|---|---|
| **v0.3.11** | `ghcr.io/get2knowio/hangar@sha256:fd57a43e07e796d204d5b181ac712f8260f8ebbe464522b5a62708dc512c9c77` | pre-Alembic (the last release before the schema-migration tooling) | pre-migration backup `hangar-pre-migration-pre-alembic-*`, then the legacy reconcile |
| **v0.4.0** | `ghcr.io/get2knowio/hangar@sha256:ed89b5668749a6893bbd0f5cb6a56c7e12e04ad53ef8d51db3515f31d3f9e4c7` | Alembic-managed, revision `e7f1a3c5b9d2` | pre-migration backup `hangar-pre-migration-e7f1a3c5b9d2-*`, then `schema.migrate.upgrade` (v0.5.0 added migration `f3b8d2a6c4e1`, catalog v3 `c6d2a8e4f1b7`, v0.5.3 `a7d3e9b1c5f2`), adding both announcement rows; against an image at the same head it would do nothing (`schema.migrate.current`, no backup) |
| **v0.5.0** | `ghcr.io/get2knowio/hangar@sha256:fa44c1f653421dfbd3b012ad270832b790c1c73b343fb210928f0a93d9902e22` | Alembic-managed, revision `f3b8d2a6c4e1` | a pre-migration backup `hangar-pre-migration-f3b8d2a6c4e1-*`, then `schema.migrate.upgrade` through `c6d2a8e4f1b7` to `a7d3e9b1c5f2`, adding catalog v3's one announcement row (not spec 018's: v0.5.0 already carries that migration); against an image at v0.5.0's head it would do nothing (`schema.migrate.current`, no backup) |

The packaged head (`a7d3e9b1c5f2`) is ahead of every start's, so every rehearsal migrates and
its interrupted-migration scenarios run. The v0.3.11 and v0.4.0 rehearsals expect two
announcement rows (spec 018's and catalog v3's), the v0.5.0 rehearsal one (catalog v3's);
`a7d3e9b1c5f2` adds an empty table and no announcement row. Upgrades from v0.5.1, v0.5.2 and
v0.5.3 are not rehearsed yet: `deploy/upgrade-starts.json` lists v0.3.11, v0.4.0 and v0.5.0 only.
An upgrade from v0.5.1 or v0.5.2 to v0.5.4 or the current image is below the head: it takes a
pre-migration backup `hangar-pre-migration-c6d2a8e4f1b7-*` and runs `schema.migrate.upgrade` to
`a7d3e9b1c5f2`, adding no announcement row; the release smoke of v0.5.3 ran that upgrade from a
volume v0.5.2 initialised, on both platforms. An upgrade from v0.5.3 to v0.5.4 or the current
image is at the same head and does nothing (`schema.migrate.current`, no backup); the release
smoke of v0.5.4 started from a volume v0.5.3 initialised, on both platforms.

## Upgrade

1. **Take a backup** and set it aside as the *pre-upgrade backup* ([backup-restore.md](backup-restore.md)):
   ```bash
   scripts/ops/backup.sh --container hangar --out-dir /srv/hangar-backups
   ```
2. Note the image you are running now (`docker inspect -f '{{.Config.Image}}' hangar`). That is your rollback image.
3. Pull and start the new image with the **same** `deploy/.env`, the same `HANGAR_SECRET_KEY` and the same volume:
   ```bash
   docker compose -f deploy/docker-compose.yml up -d   # with the new image tag
   ```
4. Watch the start: `docker logs -f hangar`. A successful migration logs, in order:
   - `schema.migrate.backup`: the automatic pre-migration backup. The path is `/data/backups/hangar-pre-migration-<from>-<UTC>.db`, where `<from>` is the old revision or `pre-alembic`;
   - `schema.migrate.legacy_reconcile` (from v0.3.11) or `schema.migrate.upgrade` (from v0.4.0 or later, when the image has newer migrations);
   - `schema.migrate.complete`.

   A restart at the same version logs `schema.migrate.current`, migrates nothing and takes no backup. So does an upgrade between two releases with the same schema revision (v0.4.0 to v0.5.0 is not one, since v0.5.0 adds `f3b8d2a6c4e1`; v0.5.0 to v0.5.1 is not one either, since v0.5.1 adds `c6d2a8e4f1b7`; v0.5.1 to v0.5.2 is one; v0.5.2 to v0.5.3 is not, since v0.5.3 adds `a7d3e9b1c5f2`; v0.5.3 to v0.5.4 is one, and so today is v0.5.4 to the current image).
5. Verify the instance:
   - `/health` returns ok;
   - `GET /api/v1/access` shows `credentials.unreadable: 0`;
   - your connections, pending PRs and recent audit entries are present.

How the migration is made safe:

- **It runs in a single transaction.** On SQLite every DDL and data step of every revision commits together or not at all. A failure, a crash or a kill leaves the database at its **starting** revision, never half-migrated.
- **A pre-migration backup is written first**, integrity-checked, and never pruned automatically. If it cannot be written (full or read-only volume), Hangar refuses to migrate.
- **An unknown revision is refused.** A database written by a newer Hangar than the image you started makes this image refuse to touch it (`startup.migration_failed`, "does not know").

Upgrading "twice" is safe. Restoring the same pre-upgrade backup and upgrading it again produces
the same content, byte for byte at the logical level (CI compares content digests). Restarting
an upgraded instance is a no-op.

## Rollback

Use rollback when the new version misbehaves after an upgrade. **Rollback is "restore the
pre-upgrade backup, then start the previous image."**

```bash
docker compose -f deploy/docker-compose.yml stop hangar
scripts/ops/restore.sh --backup /srv/hangar-backups/<pre-upgrade backup>.db \
  --volume deploy_hangar-data --image <previous image> --replace
# set the previous image tag in your compose file / HANGAR_IMAGE, then:
docker compose -f deploy/docker-compose.yml up -d
```

- If you have no manual backup, use the automatic one. Copy `/data/backups/hangar-pre-migration-…db` out of the volume and restore it the same way.
- **Data written after the upgrade is lost.** That includes new audit entries, PRs opened by the new version and suppressions added since. Export or note anything you need first. PRs opened on the provider still exist there; the restored instance simply does not know it opened them.
- Use the same `HANGAR_SECRET_KEY`.

### Image-only downgrade is unsupported

Do **not** start an older image on an upgraded volume. v0.3.11 predates the schema
bookkeeping: it cannot see the Alembic stamp or the newer columns, so it neither refuses nor
migrates, and its writes would not respect newer invariants. Releases from spec 007 onward
refuse a database whose revision they do not know. Always roll back with the pre-upgrade
backup. CI records what each starting release (v0.3.11, v0.4.0 and v0.5.0) does on an upgraded volume
as a non-gating observation (`image-only-downgrade` in each rehearsal report).

### If a start fails during an upgrade

See [failure-signals.md](failure-signals.md). In short:

- `startup.database_unavailable`: nothing changed. Fix the volume, path or lock and start again.
- `startup.migration_failed`: the migration rolled back and the database is at its starting revision. Fix the cause named in `reason` and start again, **or** roll back as above.
