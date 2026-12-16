# Contract: the upgrade and recovery rehearsal

`scripts/ops/rehearse.py --image REF --previous REF --platform P [--report-dir DIR] [--port N]`

Stdlib Python, Docker required. Runs every scenario below in order against fresh named volumes it creates and always removes, publishing only on `127.0.0.1`. Exit 0 only when every scenario passes. Writes `rehearsal-report.json` (data-model.md) and `rehearsal-report.md`, plus each container's log.

| # | Scenario | Asserts |
|---|---|---|
| 1 | `seed-previous` | v0.3.11 healthy; seeding via its API succeeds; baseline counts recorded |
| 2 | `backup-pre-upgrade` | `backup.sh` on the running v0.3.11 container produces a verified backup whose counts equal the baseline |
| 3 | `upgrade-1` | new image healthy on the v0.3.11 volume; revision = packaged head; a pre-migration backup exists; counts equal baseline; demo/live labels; API state (connections, selection, suppressions, pending remediation, captured PRs, policy, audit) |
| 4 | `restart-noop` | restart: healthy, revision unchanged, no new pre-migration backup |
| 5 | `upgrade-2` | restore the pre-upgrade backup into a new volume, upgrade again: counts and revision identical to `upgrade-1` |
| 6 | `interrupted-migration-readonly` | database file read-only: new image exits non-zero with `startup.migration_failed`; database still pre-Alembic with baseline counts; after restoring permissions, converges |
| 7 | `interrupted-migration-killed` | `docker kill`s, each on a fresh copy of the pre-upgrade backup: a coarse sweep (0.4–2.2 s after `docker run`) finds the window between "not yet migrating" and "migrated", then eight kills are aimed inside it: the database is either pre-Alembic or at head with baseline counts, and the next start converges; the phase each kill reached (before/during/after the migration) and whether it left a hot journal are recorded, not assumed |
| 8 | `database-unavailable-path` | unopenable database path: exit non-zero with `startup.database_unavailable`; normal start afterwards |
| 9 | `database-unavailable-locked` | another process holds an exclusive lock: `startup.database_unavailable`; healthy once released |
| 10 | `wrong-key` | healthy; `startup.credentials_unreadable`; posture `unreadable-credentials`; live connection action 409; restart with the right key → readable |
| 11 | `restore-clean-instance` | online backup of the upgraded instance → new volume → new image with isolation and forward-auth: counts equal; unauthenticated 401/403, identity without the proxy secret 401/403, authenticated 200; isolation warning; live listing and connection removal refused 409; audit continuity after a new demo remediation; elapsed recovery time recorded |
| 12 | `newer-revision-refused` | database stamped at an unknown revision: exit non-zero with `startup.migration_failed` |
| 13 | `rollback` | pre-upgrade backup restored into a new volume, v0.3.11 healthy with baseline counts |
| 14 | `image-only-downgrade` | **non-gating observation**: what v0.3.11 does on the upgraded volume (recorded as `observed`, never pass/fail) |
| 15 | `artifacts-secret-free` | no generated key or proxy secret appears in any uploaded file (report, container logs, backups) |

A `setup` step (pull images, generate per-run keys, record the packaged head and both image IDs) precedes them. `inspect` after a kill reads the committed state behind a hot journal from a private copy (`hot_journal: true`), never by writing the volume.

## CI job

`.github/workflows/image.yml` job `rehearsal`, one leg per platform in `deploy/platforms.json`, `contents: read` only, builds `deploy/Dockerfile` with `cache-from` the smoke job's scope (no cache write), runs the driver with `--previous ghcr.io/get2knowio/hangar@sha256:fd57a43e07e796d204d5b181ac712f8260f8ebbe464522b5a62708dc512c9c77` (v0.3.11), uploads `rehearsal-<slug>` with the report and logs even on failure.
