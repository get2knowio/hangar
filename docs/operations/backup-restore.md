# Backup and restore

Tools (standard-library Python and bash, in `scripts/ops/`):

- `hangar_backup.py` provides `create | verify | restore | inspect`. Each prints one JSON document. Exit codes: 0 ok, 1 refused or failed, 2 usage. It runs on the host or inside **any** Hangar image (it needs no `sqlite3` binary and predates nothing), and it never reads the key. Contract: `specs/007-upgrade-backup-recovery/contracts/backup-tool.md`.
- `backup.sh --container hangar [--out-dir DIR]` backs up a **running** container through the container's own Python.
- `restore.sh --backup FILE --volume VOLUME --image IMAGE [--replace]` restores into a Docker volume using the image's own user, so file ownership is right.

## Take a backup

```bash
scripts/ops/backup.sh --container hangar --out-dir /srv/hangar-backups
# → /srv/hangar-backups/hangar-20261215T120000Z.db  (+ .json manifest)
```

The script:

1. uses SQLite's **online backup API**, so the copy is consistent while Hangar keeps serving and syncing;
2. writes the copy to `/data/backups/` inside the volume, runs `PRAGMA integrity_check` on it and writes a manifest (`format`, `created_at`, `bytes`, `sha256`, `schema_revision`, per-table `counts`, `integrity`, plus a note that the encrypted credentials are present and the key is not);
3. copies both files to `--out-dir` and **verifies them again on the host**.

It never overwrites an existing backup. A failed copy leaves only a `.partial` file, never a
backup that looks good but is not.

Keep backups off the host. Keep `HANGAR_SECRET_KEY` in your secret store, **not** next to the
backups. Prune `/data/backups/` (manual and automatic pre-migration backups) yourself; nothing
deletes them automatically.

If Hangar is stopped, copy `hangar.db` out of the volume and run
`python3 scripts/ops/hangar_backup.py create --db <copy> --out <backup>` on the host.

## Verify a backup

```bash
python3 scripts/ops/hangar_backup.py verify --backup /srv/hangar-backups/hangar-20261215T120000Z.db
```

`ok: false` (exit 1) means the integrity check failed, or the file no longer matches the
manifest's checksum or row counts. Do not restore it.

## Restore

```bash
docker compose -f deploy/docker-compose.yml stop hangar            # no writer may race a restore
scripts/ops/restore.sh --backup /srv/hangar-backups/hangar-20261215T120000Z.db \
  --volume deploy_hangar-data --image ghcr.io/get2knowio/hangar:<the tag you run> --replace
docker compose -f deploy/docker-compose.yml start hangar           # same HANGAR_SECRET_KEY as the backup
```

Compose names the volume `<project>_hangar-data`, which is `deploy_hangar-data` when run from `deploy/`. Confirm with `docker volume ls`.

`restore.sh` does the following:

1. verifies the backup on the host;
2. refuses if a running container uses the volume;
3. refuses if the volume already holds a database or a stray `-journal`/`-wal`/`-shm`, unless you pass `--replace`. With `--replace`, those files are moved aside as `*.replaced-<UTC>` inside the volume and never deleted. A stale journal is never left beside a restored file, where SQLite would replay it into the wrong database;
4. copies through the online backup API into a temporary file, checks it, then renames it into place.

To restore into a **new** volume (a clean instance, a drill), name a volume that does not exist
yet. `restore.sh` creates it.

Use the image tag whose schema matches the backup, or a newer one: a newer image upgrades the
restored database on its first start, writing a pre-migration backup first. Starting an
**older** image on a newer database is refused (see [upgrade-rollback.md](upgrade-rollback.md)).

## Check the restore

```bash
docker run --rm -i -v deploy_hangar-data:/data --entrypoint python <image> - inspect --db /data/hangar.db \
  < scripts/ops/hangar_backup.py
```

Compare `counts` with the backup's manifest. Then, in the UI or through the API, check the following:

- `GET /api/v1/access` shows `credentials.unreadable: 0`. A non-zero value means the key does not match the backup.
- Anonymous requests are refused in your access mode.
- Pending PRs are listed.
- `GET /api/v1/providers/audit` ends with the entries you expect.

`inspect` reads the database without changing it. If a start was killed mid-write and left a hot
journal, `inspect` reports `hot_journal: true` and the committed state, read from a private copy.
The next Hangar start rolls the journal back itself.
