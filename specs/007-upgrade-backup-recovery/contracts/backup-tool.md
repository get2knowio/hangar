# Contract: `scripts/ops/hangar_backup.py`

Stdlib-only (Python ≥ 3.11). Runs on a host, on a CI runner, or inside any Hangar image (`docker exec -i <c> python - <command> … < scripts/ops/hangar_backup.py`). Every command prints one JSON document on stdout; diagnostics go to stderr. Exit 0 on success, 1 on a refused/failed operation, 2 on bad usage.

| Command | Arguments | Behaviour |
|---|---|---|
| `create` | `--db PATH --out PATH` | Online backup (`sqlite3.Connection.backup`) into `--out` (refuses if it exists; creates parent dirs), `PRAGMA integrity_check` on the copy, writes `--out` + `.json` manifest (data-model.md). Prints the manifest. |
| `verify` | `--backup PATH` | Integrity check; when a manifest exists, its `sha256` must match. Prints `{ok, sha256, schema_revision, counts}`; exit 1 if not ok. |
| `restore` | `--backup PATH --db PATH [--replace]` | Verifies first. Refuses if `--db` (or its `-wal`/`-shm`) exists unless `--replace`, which renames them to `<name>.replaced-<UTC>`. Copies through the backup API into a temp file in the target dir, integrity-checks, `os.replace`s into place. Prints `{restored, schema_revision, counts, replaced}`. |
| `inspect` | `--db PATH` | Prints `{schema_revision, counts, integrity}` without modifying anything (read-only URI). |

Never reads environment variables and never prints row contents.

## Docker wrappers

- `scripts/ops/backup.sh --container NAME [--out-dir DIR]` → runs `create` inside the container to `/data/backups/hangar-<UTC>.db`, then `docker cp`s the file and manifest to `DIR` (default `./hangar-backups`). Prints the host path.
- `scripts/ops/restore.sh --backup FILE --volume VOLUME --image IMAGE [--replace]` → refuses when a running container mounts `VOLUME`; runs `restore` with the image's interpreter, the backup bind-mounted read-only and the volume at `/data`.
