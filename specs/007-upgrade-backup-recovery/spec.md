# Feature Specification: Rehearsed Upgrade, Backup and Recovery

**Feature Branch**: `007-upgrade-backup-recovery`

**Created**: 2026-12-15

**Status**: Draft

**Input**: User description: "Specify an operator runbook for a new SQLite volume, upgrade from the last supported image and recovery on a replacement host. Test Postgres separately if claimed. Inventory persistent state, consistent backup procedure, separately protected encryption keys, configuration, CA files and external callback settings. Explain what cannot be recovered without the key. State when writes and sync must stop and how to prevent a restored drill from contacting production providers. Seed representative connections, selections, cached findings, suppressions, pending PRs and audit entries. Rehearse upgrade twice, interrupted migration, unavailable database, wrong key and restoration into a clean instance. Verify counts, credential usability, access restrictions, pending state and audit continuity. Record elapsed recovery time, failure signals and safe retry instructions. Demonstrate rollback with the pre-upgrade backup and compatible image where schema changes make an image-only downgrade unsafe."

**Source**: "Hangar — Before We Announce", prompt 09 ("Rehearse upgrade, backup and recovery"). Run as one of three parallel pipeline runs; spec number pre-assigned.

## Context

Observed on 2026-12-15 at `main` `ebe7da9`:

- **No operator runbook exists.** README and CONTRIBUTING describe how to start Hangar on a named volume (`hangar-data:/data`, SQLite at `/data/hangar.db`) and say Postgres is an optional upgrade path. Nothing says what to back up, how to do it consistently, where the encryption key must live, or how to upgrade, roll back or recover.
- **The last released image is `v0.3.11`** (`ghcr.io/get2knowio/hangar:0.3.11`, index `sha256:fd57a43e…`). It predates Alembic management: it runs `ensure_schema` (create_all + additive column reconcile) and never writes `alembic_version`. `main` classifies such a database as **legacy**, reconciles it, backfills `connections.is_demo` and stamps head (`backend/src/hangar/persistence/db.py`, `apply_migrations`).
- **Startup migration is not atomic on SQLite.** The legacy path runs create_all, the column reconcile (including the `is_demo` backfill) and `alembic stamp` as separate steps, on separate connections. Python's `sqlite3` driver commits DDL outside a transaction, so a process killed after `ALTER TABLE connections ADD COLUMN is_demo` and before the backfill leaves seeded demo connections labelled live; the next start sees the column present and never backfills, so those connections fail closed as "no credential". The managed path (`alembic upgrade head` via `migrations/env.py`) has the same driver behaviour.
- **No backup is taken before a migration**, and a database stamped at a revision the image does not know (a newer image's schema) fails with Alembic's raw "Can't locate revision" traceback.
- **An unavailable database** (unopenable path, locked file, refused Postgres connection) surfaces as an unstructured traceback from the lifespan; there is no named failure signal and no retry advice.
- **A wrong encryption key** is already handled at use time (spec 003): credentials read as `unreadable` in `GET /api/v1/access`, credentialed calls answer 409, and rotation via `HANGAR_SECRET_KEY_PREVIOUS` exists. Nothing is logged at startup.
- **Nothing stops a restored copy from contacting production providers.** A restore drill started with the production credentials and key will poll the providers, can open pull requests, and removing a GitHub App connection uninstalls the App installation on GitHub.
- **Postgres is not claimed for the beta.** The adopted decision `DEC-2026-12-15` lists Postgres as *excluded, experimental: never executed in tests or CI*; the matrix row for Postgres is experimental.
- CI pull-request runners have Docker (`.github/workflows/image.yml` builds the image natively per platform and runs `scripts/release/smoke_image.sh`). This development container has no Docker daemon.

## Clarifications

### Session 2026-12-15

Run unattended. Each question was answered with the recommended option and encoded below.

- Q: Is Postgres claimed, so that it must be rehearsed separately? → A: **No.** The adopted scope decision excludes Postgres as experimental and never executed. The runbook covers SQLite (the default and only claimed datastore); it marks Postgres backup and recovery as unrehearsed and experimental, names the tool an operator would use (`pg_dump`/`pg_restore` with the same key rules), and the release ledger keeps Postgres experimental. No Postgres CI job is added (FR-020).
- Q: What is the consistent backup procedure? → A: **SQLite's online backup API**, run by the Python interpreter already inside the running container, so it works on every released image including v0.3.11 and needs no `sqlite3` binary. It yields a transactionally consistent copy while the app runs. A **cold copy** with the container stopped is the documented alternative. Every backup is integrity-checked and gets a manifest (checksum, schema revision, per-table row counts, size, time) that never contains a secret (FR-003, FR-004).
- Q: How is a restored drill prevented from contacting production providers? → A: Two layers. **Primary:** run the drill on a container network with no egress and never reuse production callback URLs. **In-app:** a documented setting `HANGAR_ISOLATE_PROVIDERS=true` makes every live connection refuse provider calls at the provider seam (sync, remediation, repo listing, bulk remediation), refuses the routes that reach a provider outside that seam (the GitHub App flow and connection removal, which uninstalls an App installation), does not start the background poller, and is shown as an access-posture warning. Demo connections keep working. An unparseable value refuses to start; it only ever restricts and never weakens a security gate (FR-011–FR-014).
- Q: Should startup take its own backup before migrating? → A: **Yes, for SQLite, whenever a migration is pending** (a legacy database, or a managed database below head). The copy is written next to the database under `backups/` before any schema change; if it cannot be written, startup refuses to migrate. It is a safety net; the runbook still requires an operator backup before every upgrade (FR-007).
- Q: How is an interrupted migration made safe? → A: **One transaction.** Each startup migration path (fresh, legacy, managed) runs inside a single database transaction with explicit `BEGIN` on SQLite, so an interruption at any point leaves the database exactly as before and the next start redoes the whole step. The legacy `is_demo` backfill is idempotent. (FR-006, FR-008).
- Q: Is an image-only downgrade supported? → A: **No.** Rollback is always "restore the pre-upgrade backup, start the image that wrote it". The image refuses, with a named signal and the rollback instruction, to start on a database stamped at a revision it does not know (FR-009, FR-018).
- Q: What does "rehearse upgrade twice" mean? → A: Two independent upgrades from the same pre-upgrade backup must produce identical state, and restarting an upgraded instance must be a no-op migration (FR-016).
- Q: Where does the rehearsal run, given this container has no Docker? → A: **In pull-request CI**, as a new job in `image.yml` on each claimed platform, against the PR-built image and the published `v0.3.11` image pinned by digest. Its report (timings, signals, counts) is uploaded as an artifact; a passing run is packaged evidence (FR-015).
- Q: What about a real replacement host and real-provider credentials after restore? → A: **Deferred to the owner** (brief scope rule). The rehearsal proves restore into a clean instance on a fresh volume and that credentials decrypt with the right key and do not with a wrong one, using fixture credentials and the demo provider. One follow-up issue tracks the owner-run drill on a real replacement host with real credentials (FR-021).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Back up a running instance and restore it into a clean one (Priority: P1)

An operator takes a consistent backup of a running Hangar, keeps the encryption key separately, and can bring the whole instance back on a fresh volume: same connections, selections, cached findings, suppressions, pending pull requests, policy and audit history, with credentials readable.

**Why this priority**: Without a tested backup and restore, every other recovery promise is empty. It is also the mechanism for rollback.

**Independent Test**: Seed representative state, take a backup with the documented command while the app runs, restore it into a new volume, start the image with the same key and compare row counts, API views and credential readability against the source.

**Acceptance Scenarios**:

1. **Given** a running instance with representative state, **When** the operator runs the documented backup, **Then** a single file plus a manifest are produced, the file passes an integrity check, and the manifest records the checksum, schema revision and per-table row counts and contains no secret.
2. **Given** a backup and its key, **When** the operator restores it into an empty volume and starts the image, **Then** every table's row count equals the manifest, the API shows the same connections, repo selections, suppressions, pending remediations and audit entries, and every stored credential reads as usable.
3. **Given** a target volume that already holds a database, **When** the operator restores without the explicit replace option, **Then** the restore refuses and changes nothing.
4. **Given** a backup whose file no longer matches its manifest checksum, **When** it is verified or restored, **Then** it is refused.
5. **Given** a restored instance, **When** a new auditable action is taken, **Then** it is appended after the restored entries and no restored entry changes (audit continuity).

---

### User Story 2 - Upgrade from the last released image, repeatably (Priority: P1)

An operator running v0.3.11 upgrades to the new image on the same volume. The schema migrates, the state survives, and doing it again from the same starting point gives the same result.

**Why this priority**: Upgrading is the most frequent risky operation, and v0.3.11 databases take the one-off legacy path.

**Independent Test**: Start v0.3.11 on a new volume, seed state through its API, back it up, start the new image on that volume, verify head revision and unchanged state; restore the same backup into a second volume and upgrade again; compare.

**Acceptance Scenarios**:

1. **Given** a v0.3.11 volume with seeded state, **When** the new image starts on it, **Then** it reaches the packaged migration head, takes a pre-migration backup, keeps every row, labels credential-less seeded connections as demo and credentialed ones as live, and serves the same state.
2. **Given** the same pre-upgrade backup restored twice, **When** each copy is upgraded, **Then** both upgraded databases have identical row counts and revision.
3. **Given** an upgraded instance, **When** it restarts, **Then** no migration and no new pre-migration backup happen.

---

### User Story 3 - Fail safely and say how to retry (Priority: P1)

When startup cannot proceed (migration interrupted or failing, database unavailable, unknown newer schema, wrong key), Hangar never serves a half-migrated schema, names the failure in its logs, and the runbook gives a safe retry.

**Why this priority**: Recovery happens under stress; an unnamed traceback or a half-migrated database turns an outage into data loss.

**Independent Test**: For each fault, start the image under the fault, observe the exit and the named signal, confirm the database is unchanged, remove the fault, retry, observe convergence.

**Acceptance Scenarios**:

1. **Given** a migration interrupted at any point (killed or failing), **When** the image restarts without the fault, **Then** the database is either exactly the pre-migration state or fully at head, never in between, and the next start completes the migration with all data intact.
2. **Given** a database that cannot be opened, is locked by another process, or (Postgres) refuses connections, **When** the image starts, **Then** it exits non-zero with the signal `startup.database_unavailable`, a reason and the retry advice, without printing a password, and starts normally once the cause is removed.
3. **Given** a database stamped by a newer image, **When** an older image starts on it, **Then** it refuses with `startup.migration_failed` naming the unknown revision and the rollback procedure.
4. **Given** the wrong encryption key, **When** the image starts on a restored database, **Then** it starts, logs `startup.credentials_unreadable` with the count, the access posture reports the unreadable credentials, credentialed actions answer 409, nothing is re-encrypted or destroyed, and restarting with the right key restores usability.

---

### User Story 4 - Roll back with the pre-upgrade backup (Priority: P2)

After an upgrade that has to be undone, the operator restores the pre-upgrade backup and starts the previous image, rather than pointing the old image at the migrated database.

**Why this priority**: Schema changes make image-only downgrades unsafe; the rollback path must be proven before it is needed.

**Independent Test**: After upgrading, restore the pre-upgrade backup into a fresh volume, start v0.3.11 on it, confirm the pre-upgrade state, and confirm the new image refuses a database stamped with a revision it does not know.

**Acceptance Scenarios**:

1. **Given** a pre-upgrade backup, **When** it is restored and v0.3.11 starts on it, **Then** v0.3.11 is healthy and serves exactly the pre-upgrade row counts.
2. **Given** a database stamped at a revision the image does not know, **When** the image starts, **Then** it refuses (US3 AS-3).

---

### User Story 5 - Keep a restore drill away from production providers (Priority: P2)

The operator restores production state into a drill instance and verifies it without that instance polling providers, opening pull requests or uninstalling anything.

**Why this priority**: A drill that quietly acts on the real fleet is itself an incident.

**Independent Test**: Start a restored instance with `HANGAR_ISOLATE_PROVIDERS=true` and try every provider-reaching action; each is refused with a named reason, no adapter is invoked, and the posture shows the isolation warning.

**Acceptance Scenarios**:

1. **Given** isolation is on, **When** the instance starts, **Then** the background poller does not start, the posture lists a `provider-isolation` warning, and startup logs `startup.provider_isolation`.
2. **Given** isolation is on, **When** the operator syncs, remediates, lists a live connection's repos, runs a bulk remediation, uses the GitHub App flow or removes a connection, **Then** each is refused (409) without calling a provider, and demo connections still work.
3. **Given** `HANGAR_ISOLATE_PROVIDERS` holds an unparseable value, **When** the image starts, **Then** it refuses to start.

---

### User Story 6 - Know what to protect (Priority: P1)

The operator can read one inventory of everything that has to survive a host loss — the data volume, the encryption key(s), the configuration, CA files, the session secret, external callback settings — where each lives, how it is protected, and what is lost without it.

**Why this priority**: The database alone is useless without the key; the key stored next to the backup defeats encryption at rest.

**Independent Test**: Read the runbook; every persistent-state item from the code (database tables, ciphertext columns, settings that hold secrets or files, provider-side registrations) appears with location, backup method and loss consequence.

**Acceptance Scenarios**:

1. **Given** the runbook, **When** the operator looks up any persistent item, **Then** it states where it lives, how to back it up, how it is protected, and what is lost without it.
2. **Given** a lost `HANGAR_SECRET_KEY`, **When** the operator reads the runbook, **Then** it states exactly what is unrecoverable (every stored provider credential, per-connection webhook secret and GitHub App private key / webhook secret / client secret) and what survives (everything else), and how to re-establish credentials.

### Edge Cases

- A backup taken while a write is in progress: the online backup API copies a consistent snapshot; writes after it are not in it (documented as the recovery point).
- `-wal`/`-shm` side files next to a target database at restore time: the restore refuses unless replacing, and moves them aside with the old database.
- The pre-migration backup cannot be written (disk full, read-only directory): migration is refused, nothing changes.
- The database file is read-only: the migration fails, rolls back, and the signal names the cause.
- A legacy database with a pre-rename column (`dependabot_prs`): existing fail-closed guard is preserved inside the transaction.
- Isolation enabled together with a missing key: both postures are reported; isolation never relaxes the key requirement.
- Postgres selected: the transactional migration and the unavailable-database signal apply; the pre-migration file backup is skipped and the runbook says to use `pg_dump`.

## Requirements *(mandatory)*

### Functional Requirements

**Runbook and inventory**

- **FR-001**: The project MUST ship an operator runbook under `docs/operations/` covering: a new SQLite volume, backup, restore into a clean instance, upgrade from the last supported image, rollback, recovery on a replacement host, and the restore drill.
- **FR-002**: The runbook MUST inventory all persistent state — every database table and what it holds, every encrypted column, `HANGAR_SECRET_KEY`/`HANGAR_SECRET_KEY_PREVIOUS`, `HANGAR_SESSION_SECRET`, the OIDC client secret, the proxy secret, `deploy/.env`, CA bundle files (`HANGAR_OIDC_CA_BUNDLE`), the webhook secret, and external callback settings (provider webhook URLs, GitHub App callback/setup URLs, OIDC redirect URL, the Traefik/DNS name) — with location, backup method, protection and loss consequence; it MUST state what cannot be recovered without the key, and when writes and sync must stop.

**Backup and restore tooling**

- **FR-003**: A stdlib-only tool MUST create a consistent SQLite backup with the online backup API, run an integrity check on the copy, and write a manifest with checksum, size, creation time, schema revision (or "pre-Alembic") and per-table row counts; it MUST refuse to overwrite an existing file and MUST never read or record a secret value.
- **FR-004**: The tool MUST verify a backup (integrity and manifest checksum) and restore it into a target path, refusing when the target exists unless an explicit replace option is given (which moves the old database and its side files aside), and refusing a backup that fails verification.
- **FR-005**: Docker wrappers MUST back up a running container (to a host directory) and restore a backup into a named volume using the image's own interpreter, refusing to restore into a volume a running container uses.

**Startup migration and database availability**

- **FR-006**: Each startup migration path (fresh, legacy, managed) MUST run in a single transaction; on SQLite the migration engine MUST emit an explicit `BEGIN` so DDL is transactional. An interruption MUST leave the database in its pre-migration state.
- **FR-007**: For a SQLite file database with a pending migration, startup MUST write an integrity-checked backup under `<db dir>/backups/` before changing the schema, and MUST refuse to migrate if it cannot.
- **FR-008**: The legacy `is_demo` backfill MUST be idempotent: every credential-less connection in a pre-Alembic database is demo, regardless of whether the column already existed.
- **FR-009**: Startup MUST refuse a database stamped at a revision the image does not know, with a message naming the revision and the rollback procedure.
- **FR-010**: Startup MUST distinguish an unavailable database (cannot connect, open or lock) from a failed migration, log `startup.database_unavailable` or `startup.migration_failed` with a reason and retry advice and without credentials, and exit non-zero. After migrations it MUST log `startup.credentials_unreadable` with a count when stored secrets do not decrypt.

**Restore-drill isolation**

- **FR-011**: A setting `HANGAR_ISOLATE_PROVIDERS` (boolean, default false; empty = unset) MUST, when true, make the provider seam refuse every live connection with a named error that maps to HTTP 409, while demo connections keep working.
- **FR-012**: With isolation on, the routes that reach a provider outside the seam (the GitHub App flow, connection removal) MUST be refused with 409, and the background poller MUST NOT start.
- **FR-013**: Isolation MUST be visible: a `provider-isolation` access-posture warning (contract enum value) and a `startup.provider_isolation` log line. An unparseable value MUST refuse startup.
- **FR-014**: Isolation MUST only restrict. It MUST NOT bypass or relax access mode, bind, HMAC, key or credential checks, and MUST be documented in `deploy/.env.example`, CONTRIBUTING and the runbook.

**Rehearsal**

- **FR-015**: A rehearsal MUST run in pull-request CI on each claimed platform against the PR-built image and the published v0.3.11 image pinned by digest, and upload a machine-readable report with each scenario's result, elapsed times and observed failure signals.
- **FR-016**: The rehearsal MUST seed representative state on v0.3.11 (demo and live connections, a repo selection, cached findings, suppressions, captured and pending pull requests, a policy change, audit entries, same-named repos across connections) and cover: upgrade twice, restart no-op, interrupted migration (failing and killed), unavailable database (unopenable and locked), wrong key, restore into a clean instance, access restriction on the restored instance, isolation, audit continuity, and rollback with the pre-upgrade backup and v0.3.11, plus the newer-revision refusal.
- **FR-017**: Hermetic tests MUST cover the same behaviours without Docker: a committed fixture SQL dump of a seeded v0.3.11 database (generated from the real v0.3.11 code by a committed script), backup/verify/restore, atomic migration under injected failure, the unavailable and newer-revision signals, wrong key, and every isolation refusal.

**Recording and honesty**

- **FR-018**: The runbook MUST record, per scenario, the failure signal, the safe retry and the elapsed recovery time measured by the rehearsal (citing the CI run), and MUST say image-only downgrade is unsupported.
- **FR-019**: The release ledger MUST gain claims for backup/restore, upgrade, failure handling, rollback and drill isolation; a claim's status changes only on evidence actually observed, and packaged evidence cites only a CI run observed to pass.
- **FR-020**: The runbook MUST state that Postgres backup and recovery are unrehearsed and experimental.
- **FR-021**: Recovery on a real replacement host and real-provider credential usability after restore MUST be tracked as one follow-up issue for an owner-run drill, and not claimed.

### Key Entities

- **Backup**: a single SQLite file plus a JSON manifest (format, created_at, sha256, bytes, schema revision, per-table counts, source path, tool version). Contains encrypted credentials; never the key.
- **Pre-migration backup**: a backup written by startup before a schema change, named with the source revision and a UTC timestamp.
- **Rehearsal report**: JSON with one entry per scenario (name, result, elapsed seconds, signals observed, details) plus run metadata (images, platform, revision).
- **Isolation setting**: boolean configuration that restricts provider egress for a drill instance.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: A restored instance matches its source on 100% of per-table row counts and on every API-visible item the rehearsal seeds.
- **SC-002**: Two upgrades from the same pre-upgrade backup produce identical row counts and revision; a restart of an upgraded instance performs zero migrations.
- **SC-003**: For every injected fault, the database after the failed start is byte-identical in content (same row counts and revision) to before it, and the next clean start converges.
- **SC-004**: Every failure scenario emits a named signal the runbook documents, within the rehearsal's timeout.
- **SC-005**: With isolation on, zero provider adapter calls are made for live connections across all refused actions (asserted hermetically).
- **SC-006**: The runbook states measured elapsed times for backup, restore-to-healthy and upgrade, taken from a passing CI run.

## Assumptions

- SQLite on the named volume is the supported datastore; Postgres stays experimental (DEC-2026-12-15).
- The release ledger's last released image is v0.3.11; its index digest is recorded in `docs/release/ledger.toml`.
- Fixture credentials are fake tokens against an unroutable provider host (`*.invalid`); no real provider is contacted by the rehearsal.
- Owner-held items (replacement-host drill, real credentials) are out of scope for this run.
