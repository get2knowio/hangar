# Failure signals and safe retries

Hangar logs structured JSON on stdout (`docker logs hangar`). No event carries a secret. A
database URL is printed with its password hidden.

| Event | What happened | What changed | Safe retry |
|---|---|---|---|
| `startup.database_unavailable` (error; the process exits non-zero) | the database could not be opened. `reason` names the cause: the directory or volume is missing or unwritable, the database is locked by another process, or (Postgres) the connection was refused, DNS failed or it timed out | **nothing**: no migration ran, no backup was taken | yes. Fix the cause (mount the volume, stop the other process holding the lock, start the database) and start again |
| `startup.migration_failed` (error; exits non-zero), reason "failed and was rolled back" | a migration step failed | **nothing**: the transaction rolled back and the database is at its starting revision. A pre-migration backup may exist in `/data/backups/` | yes, after fixing `reason` (for example disk space or permissions). Or roll back ([upgrade-rollback.md](upgrade-rollback.md)) |
| `startup.migration_failed`, reason "could not write the pre-migration backup" | the volume is full or read-only | **nothing**: Hangar refuses to migrate without a backup | yes, after freeing space or fixing permissions |
| `startup.migration_failed`, reason "does not know" the revision | the database was written by a **newer** Hangar than this image | **nothing** | start the newer image again, or roll back with the pre-upgrade backup. Never force it |
| `startup.migration_failed`, orphan-column reason | the database carries columns this version does not model (it was written by an unknown build) | nothing | restore a backup from a known version |
| `startup.credentials_unreadable` (warning; Hangar **runs**) | `count` live connections' credentials do not decrypt with `HANGAR_SECRET_KEY`: the wrong key, or a lost one | **nothing**: ciphertext is never cleared or re-encrypted. Live actions for those connections are refused (409) | restart with the right key. If the key is lost, re-enter credentials ([README](README.md#without-the-key)) |
| `startup.provider_isolation` (warning; Hangar runs) | `HANGAR_ISOLATE_PROVIDERS=true` | nothing; the scheduler is not started | expected on a drill. Remove the setting to cut over |
| `schema.migrate.backup` / `.legacy_reconcile` / `.upgrade` / `.complete` / `.current` / `.fresh` (info) | the normal migration path | as described | — |

A start that is **killed** mid-migration (power loss, `docker kill`, OOM) is the same as a
failed one. SQLite rolls the interrupted transaction back from its journal on the next open,
and that start migrates from the beginning. CI kills starts at ten points between 0.5 s and
6 s and checks that each leaves the database at its starting revision or at head, never in
between, with the same rows.

A container that keeps restarting (`restart: unless-stopped`) with `startup.database_unavailable`
or `startup.migration_failed` is safe to leave while you investigate: each attempt changes
nothing.

## Measured timings

The rehearsal records how long each step takes on the CI runners for the seeded fixture: 4
connections, 14 repos and a few audit entries. Real instances with more history take longer to
back up and restore; migration time does not depend much on row count. Each run's numbers are
in the `rehearsal-<platform>` artifact (`rehearsal-report.md`) and the job summary.

| Step | Report field |
|---|---|
| backup of a running instance | `backup-pre-upgrade.backup_seconds`, `restore-clean-instance.backup_seconds` |
| restore into a new volume | `upgrade-2.restore_seconds`, `restore-clean-instance.restore_seconds` |
| upgrade from v0.3.11 to healthy | `upgrade-1.upgrade_to_healthy_seconds` |
| failure detected (process exited) | `*.failure_detected_seconds` |
| restored instance to healthy | `restore-clean-instance.restore_to_healthy_seconds` |
| whole recovery (backup → restore → healthy → verified) | `restore-clean-instance.recovery_total_seconds` |
| rollback to v0.3.11 healthy | `rollback.previous_to_healthy_seconds` |
