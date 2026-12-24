# Contract: the upgrade and recovery rehearsal

`scripts/ops/rehearse.py --image REF --from RELEASE --previous REF --platform P [--report-dir DIR] [--port N]`

`--from` names a starting release in `deploy/upgrade-starts.json` (v0.3.11, the last pre-Alembic
release; v0.4.0, the first Alembic-managed one; or v0.5.0, the first past spec 018's
applicability migration) and `--previous` must be that release's pinned
image. "The start" below is that release; "the start's revision" is the Alembic revision it stamps
(none for v0.3.11). What the upgrade must log follows from the start's revision and the packaged
head (`expected_upgrade`): from v0.3.11 `schema.migrate.backup` → `legacy_reconcile` → `complete`
with a `hangar-pre-migration-pre-alembic-*` backup; from an older managed revision `backup` →
`upgrade` → `complete` with a `hangar-pre-migration-<revision>-*` backup; from a start already at
the packaged head only `schema.migrate.current`, no migration signal and no backup. Each
announcing migration an upgrade crosses adds exactly one row (`score_set_events`) to an install
with a policy: spec 018's applicability migration (`f3b8d2a6c4e1`) and catalog v3's public-only
rules (`c6d2a8e4f1b7`). So an upgrade from v0.3.11 or v0.4.0 (before both) must add two rows,
and one from v0.5.0 (which already carries spec 018's) must add one.

Stdlib Python, Docker required. Runs every scenario below in order against fresh named volumes it creates and always removes, publishing only on `127.0.0.1`. Exit 0 only when every scenario passes. Writes `rehearsal-report.json` (data-model.md) and `rehearsal-report.md`, plus each container's log.

| # | Scenario | Asserts |
|---|---|---|
| 1 | `seed-previous` | the start healthy; seeding via its API succeeds; the database is at the start's revision; baseline counts recorded |
| 2 | `backup-pre-upgrade` | `backup.sh` on the running start container produces a verified backup at the start's revision whose counts equal the baseline |
| 3 | `upgrade-1` | new image healthy on the start's volume; revision = packaged head; the expected signals logged and no other migration signal; the expected pre-migration backup (or none at the same head); counts equal baseline (plus the announcement rows above that the upgrade crosses); demo/live labels; API state (connections, selection, suppressions, pending remediation, captured PRs, policy, audit) |
| 4 | `restart-noop` | restart: healthy, revision unchanged, no new pre-migration backup |
| 5 | `upgrade-2` | restore the pre-upgrade backup into a new volume, upgrade again: counts and revision identical to `upgrade-1` |
| 6 | `interrupted-migration-readonly` | database file read-only: new image exits non-zero with `startup.migration_failed`; database still at the start's revision with baseline counts; after restoring permissions, converges. Recorded `not-applicable` (never `pass`) when the start is already at the packaged head: there is no migration to fail |
| 7 | `interrupted-migration-killed` | `docker kill`s, each on a fresh copy of the pre-upgrade backup: a coarse sweep (0.4–2.2 s after `docker run`) finds the window between "not yet migrating" and "migrated", then eight kills are aimed inside it: the database is either at the start's revision or at head with baseline counts, and the next start converges; the phase each kill reached (before/during/after the migration) and whether it left a hot journal are recorded, not assumed |
| 8 | `database-unavailable-path` | unopenable database path: exit non-zero with `startup.database_unavailable`; normal start afterwards |
| 9 | `database-unavailable-locked` | another process holds an exclusive lock: `startup.database_unavailable`; healthy once released |
| 10 | `wrong-key` | healthy; `startup.credentials_unreadable`; posture `unreadable-credentials`; live connection action 409; restart with the right key → readable |
| 11 | `restore-clean-instance` | online backup of the upgraded instance → new volume → new image with isolation and forward-auth: counts equal; unauthenticated 401/403, identity without the proxy secret 401/403, authenticated 200; isolation warning; live listing and connection removal refused 409; audit continuity after a new demo remediation; elapsed recovery time recorded |
| 12 | `newer-revision-refused` | database stamped at an unknown revision: exit non-zero with `startup.migration_failed` |
| 13 | `rollback` | pre-upgrade backup restored into a new volume, the start healthy with baseline counts and its own revision |
| 14 | `image-only-downgrade` | **non-gating observation**: what the start does on the upgraded volume (recorded as `observed`, never pass/fail) |
| 15 | `artifacts-secret-free` | no generated key or proxy secret appears in any uploaded file (report, container logs, backups) |

A `setup` step (pull images, generate per-run keys, record the packaged head and both image IDs) precedes them. `inspect` after a kill reads the committed state behind a hot journal from a private copy (`hot_journal: true`), never by writing the volume.

## CI job

`.github/workflows/image.yml` job `rehearsal`, one leg per (starting release in `deploy/upgrade-starts.json`) × (platform in `deploy/platforms.json`), named `Upgrade & recovery rehearsal from <release> (<pre-Alembic|Alembic-managed>, <platform>)`, `contents: read` only, builds `deploy/Dockerfile` with `cache-from` the smoke job's scope (no cache write), runs the driver with `--from <release> --previous <its pinned image>` (v0.3.11: `ghcr.io/get2knowio/hangar@sha256:fd57a43e07e796d204d5b181ac712f8260f8ebbe464522b5a62708dc512c9c77`; v0.4.0: `ghcr.io/get2knowio/hangar@sha256:ed89b5668749a6893bbd0f5cb6a56c7e12e04ad53ef8d51db3515f31d3f9e4c7`), uploads `rehearsal-<release>-<slug>` with the report and logs even on failure. The run passes only when no scenario fails, all ran, and the only `not-applicable` one is scenario 6 on a start at the packaged head. The report records `from` and `start_revision`.
