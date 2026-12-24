"""Async SQLAlchemy engine/session (SQLite default; Postgres via HANGAR_POSTGRES_* or URL).

The same ORM models target both engines (Constitution V — SQLite default, Postgres
documented upgrade). The URL is resolved by ``Settings.effective_database_url`` (discrete
HANGAR_POSTGRES_* vars, else HANGAR_DATABASE_URL / the SQLite default).

Startup calls :func:`apply_migrations`, which brings the database to head under Alembic
management (packaged migrations at ``hangar/migrations``): a fresh DB is created and stamped,
an already-managed DB is upgraded (so renames/drops/type-changes apply), and a legacy
``create_all`` DB (the pre-Alembic in-the-wild case, e.g. v0.3.11) is additively reconciled
then stamped — guarded against non-additive drift so a rename can't silently orphan data.
Each path is one transaction (SQLite gets an explicit ``BEGIN`` so DDL is transactional), a
SQLite file is copied to ``backups/`` before any pending migration, a revision this image
does not know is refused, and an unreachable database is reported as such (spec 007). It
fails closed on any error rather than serving a half-migrated schema, and serializes
replicas via a Postgres advisory lock. :func:`ensure_schema` (create_all + additive column
reconcile) remains as the reusable additive-heal building block.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import event, inspect, make_url, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateColumn, CreateIndex, CreateTable

from hangar.config import get_settings

log = structlog.get_logger(__name__)


class SchemaMigrationError(RuntimeError):
    """The database cannot be safely migrated on startup — fail closed rather than serve."""


class DatabaseUnavailableError(RuntimeError):
    """The database cannot be reached at all (unopenable, locked elsewhere, refused).

    Distinct from :class:`SchemaMigrationError` so the startup signal tells the operator
    whether to fix the database's availability or the migration (spec 007 FR-010). The
    message names the database with any password hidden.
    """


# Advisory-lock key (a bigint) so concurrent replicas serialize their migration run on
# Postgres; arbitrary fixed constant ("HANG"). SQLite is single-node, so it's a no-op there.
_MIGRATION_LOCK_KEY = 0x48414E47


class Base(DeclarativeBase):
    """Declarative base for all persistence models."""


_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        url = get_settings().effective_database_url
        is_sqlite = url.startswith("sqlite")
        # SQLite needs check_same_thread off for the async driver pool. Postgres benefits
        # from pre-ping so a long-running poller survives dropped idle connections.
        connect_args = {"check_same_thread": False} if is_sqlite else {}
        _engine = create_async_engine(
            url, future=True, connect_args=connect_args, pool_pre_ping=not is_sqlite
        )
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    global _sessionmaker
    if _sessionmaker is None:
        _sessionmaker = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _sessionmaker


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: yields a session, rolls back on error."""
    async with get_sessionmaker()() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


async def create_all() -> None:
    # Import models so they register on Base.metadata before create_all.
    from hangar.persistence import models  # noqa: F401

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(create_absent_tables)


def create_absent_tables(sync_conn: Connection) -> None:
    """``Base.metadata.create_all``, deterministically: every wholly-absent table in dependency
    order, each followed by its indexes in NAME order.

    ``create_all`` emits a table's indexes by iterating ``Table.indexes`` — a set of objects
    hashed by identity, so the order changes from one process to the next — and SQLite
    records schema objects in creation order. Two starts from the same legacy database then
    produced different schemas (``iterdump`` lists ``agent_fix_requests``' three indexes in
    either order), and the upgrade rehearsal's "the same backup upgrades to the same
    content" check failed on ordering alone. Like ``create_all``, an existing table is left
    untouched (its columns are :func:`_reconcile_columns`' job).
    """
    present = set(inspect(sync_conn).get_table_names())
    for table in Base.metadata.sorted_tables:
        if table.name in present:
            continue
        sync_conn.execute(CreateTable(table))
        for index in sorted(table.indexes, key=lambda i: str(i.name)):
            sync_conn.execute(CreateIndex(index))


async def ensure_schema() -> None:
    """Bring the database up to the current ORM schema at startup (idempotent).

    Runs :func:`create_all` (adds missing tables) then reconciles missing *columns* against
    the ORM metadata — the schema drift an in-place image upgrade produces when a release
    adds a column to a table an older version already created. Additive and nullable-safe:
    a NOT NULL column without a default can't be back-filled here, so it is logged and
    skipped rather than failing startup. Renames/drops/type-changes are not handled.
    """
    from hangar.persistence import models  # noqa: F401 — register tables on Base.metadata

    await create_all()
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(_reconcile_columns)


def _reconcile_columns(conn: Connection) -> None:
    """Add any model columns absent from an existing table (in-place ALTER ... ADD COLUMN)."""
    inspector = inspect(conn)
    dialect = conn.dialect
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue  # create_all already handles wholly-absent tables
        existing = {c["name"] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing:
                continue
            if not column.nullable and column.default is None and column.server_default is None:
                log.warning(
                    "schema.reconcile.skipped_non_nullable_column",
                    table=table.name,
                    column=column.name,
                    detail="needs a data-migration; add it manually",
                )
                continue
            spec = CreateColumn(column).compile(dialect=dialect)
            conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN {spec}'))
            log.info("schema.reconcile.added_column", table=table.name, column=column.name)
            if (table.name, column.name) == ("connections", "is_demo"):
                _backfill_is_demo(conn)
            if (table.name, column.name) == ("remediations", "simulated"):
                _convert_legacy_fixed(conn)
            if (table.name, column.name) == ("repos", "traits"):
                _announce_applicability(conn)
                _announce_public_only_rules(conn)


def _backfill_is_demo(conn: Connection) -> None:
    """Mirror migration a7c3e9d1b2f4's backfill on the pre-Alembic reconcile path (spec 003):
    a row with no stored credential has always been served by the simulator, so it is
    labeled demo — the honest label — rather than becoming a live connection that fails."""
    conn.execute(
        text("UPDATE connections SET is_demo = :t WHERE credential_ciphertext IS NULL").bindparams(
            t=True
        )
    )
    log.info("schema.reconcile.backfilled", table="connections", column="is_demo")


def _convert_legacy_fixed(conn: Connection) -> None:
    """Mirror migration c9f0d2e4a6b8's data step on the pre-Alembic reconcile path (spec 009):
    a live ``fixed`` row was decided by a click or a write request, never a provider read, so it
    keeps its evidence class (``merged``/``applied``) without the pass; demo rows are labelled
    simulated."""
    conn.execute(
        text(
            "UPDATE remediations SET state = CASE WHEN kind = 'settings_patch' THEN 'applied' "
            "ELSE 'merged' END WHERE state = 'fixed' AND connection_id IN "
            "(SELECT id FROM connections WHERE is_demo = :f)"
        ).bindparams(f=False)
    )
    conn.execute(
        text(
            "UPDATE remediations SET simulated = :t WHERE connection_id IN "
            "(SELECT id FROM connections WHERE is_demo = :t)"
        ).bindparams(t=True)
    )
    log.info("schema.reconcile.converted_legacy_fixed", table="remediations")


# Mirrors migration f3b8d2a6c4e1 (spec 018): the upgrade announcement, its actor and its date.
_APPLICABILITY_ANNOUNCEMENT = (
    "Applicability rules introduced: pinned_deps, actions_pinned_sha, dangerous_workflow, "
    "release_health, signed_releases, lockfile, two_fa now count only where they apply"
)
_APPLICABILITY_ANNOUNCED_AT = datetime(2026, 12, 22, tzinfo=UTC)


def _announce_applicability(conn: Connection) -> None:
    """Mirror migration f3b8d2a6c4e1's data step on the pre-Alembic reconcile path (spec 018):
    an install that already holds a policy gets one install-scope score-history entry naming
    the applicability rules introduced, so its changed figures read as a rule change. Written
    at most once, dated when the rules entered the catalog (an upgrade replays identically)."""
    if not conn.execute(text("SELECT count(*) FROM policy")).scalar_one():
        return
    if conn.execute(
        text("SELECT count(*) FROM score_set_events WHERE annotation = :a").bindparams(
            a=_APPLICABILITY_ANNOUNCEMENT
        )
    ).scalar_one():
        return
    from sqlalchemy import insert

    from hangar.persistence.models import ScoreSetEventRow

    conn.execute(
        insert(ScoreSetEventRow).values(
            timestamp=_APPLICABILITY_ANNOUNCED_AT,
            actor="hangar upgrade",
            scope="install",
            added=[],
            removed=[],
            annotation=_APPLICABILITY_ANNOUNCEMENT,
        )
    )
    log.info("schema.reconcile.announced", table="score_set_events", change="applicability")


# Mirrors migration c6d2a8e4f1b7 (catalog v3): its announcement, actor and date.
_PUBLIC_ONLY_ANNOUNCEMENT = (
    "Catalog v3: secret_scanning and dep_review now count only on public repositories "
    "(paid add-ons on private ones); private_vulnerability_reporting added in preview"
)
_PUBLIC_ONLY_ANNOUNCED_AT = datetime(2026, 12, 24, tzinfo=UTC)


def _announce_public_only_rules(conn: Connection) -> None:
    """Mirror migration c6d2a8e4f1b7's data step on the pre-Alembic reconcile path (catalog v3),
    exactly as :func:`_announce_applicability` mirrors spec 018's: one install-scope entry on an
    install that holds a policy, written at most once, dated when the rules entered the catalog.
    A pre-Alembic database predates both migrations, so it crosses both and gets both entries."""
    if not conn.execute(text("SELECT count(*) FROM policy")).scalar_one():
        return
    if conn.execute(
        text("SELECT count(*) FROM score_set_events WHERE annotation = :a").bindparams(
            a=_PUBLIC_ONLY_ANNOUNCEMENT
        )
    ).scalar_one():
        return
    from sqlalchemy import insert

    from hangar.persistence.models import ScoreSetEventRow

    conn.execute(
        insert(ScoreSetEventRow).values(
            timestamp=_PUBLIC_ONLY_ANNOUNCED_AT,
            actor="hangar upgrade",
            scope="install",
            added=[],
            removed=[],
            annotation=_PUBLIC_ONLY_ANNOUNCEMENT,
        )
    )
    log.info("schema.reconcile.announced", table="score_set_events", change="public_only_rules")


def _migrations_dir() -> Path:
    """Absolute path to the packaged Alembic migrations (they ship inside the wheel, so this
    resolves identically in a dev checkout and in the container — no CWD dependence)."""
    return Path(__file__).resolve().parent.parent / "migrations"


def _alembic_config() -> Config:
    """Build an Alembic ``Config`` programmatically (no ini needed at runtime).

    ``env.py`` resolves the database URL from Settings itself, so only ``script_location``
    has to be pinned to the packaged migrations directory.
    """
    cfg = Config()
    cfg.set_main_option("script_location", str(_migrations_dir()))
    return cfg


def _run_alembic(action: str) -> None:
    """Run an Alembic command synchronously — MUST be called inside a worker thread.

    ``env.py`` drives its own async engine via ``asyncio.run``; invoking these on the app's
    running event loop would raise "asyncio.run() cannot be called from a running loop".
    """
    cfg = _alembic_config()
    if action == "upgrade":
        command.upgrade(cfg, "head")
    elif action == "stamp":
        command.stamp(cfg, "head")
    else:  # pragma: no cover - programmer error
        raise ValueError(f"unknown alembic action: {action}")


def _script_directory() -> ScriptDirectory:
    return ScriptDirectory.from_config(_alembic_config())


def install_sqlite_transactional_ddl(sync_engine: Engine) -> None:
    """Make every transaction on ``sync_engine`` a real SQLite transaction, DDL included.

    Python's ``sqlite3`` driver (which aiosqlite wraps) only opens a transaction before
    DML, so ``ALTER TABLE``/``CREATE TABLE`` commit on their own and a migration killed
    halfway leaves a half-migrated schema (spec 007 research R2). Taking transaction control
    away from the driver and emitting ``BEGIN`` ourselves is SQLAlchemy's documented remedy.
    Used only for migration engines; request handling keeps the driver default.
    """

    @event.listens_for(sync_engine, "connect")
    def _no_driver_transactions(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.isolation_level = None

    @event.listens_for(sync_engine, "begin")
    def _explicit_begin(conn: Connection) -> None:
        conn.exec_driver_sql("BEGIN")


def _migration_engine(url: str) -> AsyncEngine:
    """A short-lived engine for the startup migration (NullPool, transactional DDL)."""
    is_sqlite = url.startswith("sqlite")
    connect_args = {"check_same_thread": False} if is_sqlite else {}
    engine = create_async_engine(url, poolclass=NullPool, connect_args=connect_args)
    if is_sqlite:
        install_sqlite_transactional_ddl(engine.sync_engine)
    return engine


def _safe_url(url: str) -> str:
    """The database URL with any password hidden (safe to log or show)."""
    try:
        return make_url(url).render_as_string(hide_password=True)
    except Exception:  # noqa: BLE001 - an unparseable URL is still reported, just not echoed
        return "<unparseable database URL>"


def sqlite_file(url: str) -> Path | None:
    """The file behind a SQLite URL, or None for another engine or an in-memory database."""
    try:
        parsed = make_url(url)
    except Exception:  # noqa: BLE001
        return None
    if not parsed.drivername.startswith("sqlite"):
        return None
    database = parsed.database or ""
    if not database or database == ":memory:" or database.startswith("file:"):
        return None
    return Path(database)


def _classify_schema(sync_conn: Connection) -> str:
    """Classify the database as ``managed`` (Alembic-stamped), ``legacy`` (a ``create_all``
    database with app tables but no ``alembic_version``), or ``fresh`` (no app tables)."""
    inspector = inspect(sync_conn)
    if inspector.has_table("alembic_version"):
        return "managed"
    model_tables = {t.name for t in Base.metadata.sorted_tables}
    present = set(inspector.get_table_names())
    return "legacy" if model_tables & present else "fresh"


def _inspect_state(sync_conn: Connection) -> tuple[str, str | None]:
    """``(state, current revision)``; the revision is None unless the database is managed."""
    state = _classify_schema(sync_conn)
    if state != "managed":
        return state, None
    return state, MigrationContext.configure(sync_conn).get_current_revision()


def _orphan_columns(sync_conn: Connection) -> list[tuple[str, str]]:
    """DB columns absent from the current ORM models — evidence of a rename/drop that
    additive reconciliation cannot heal without orphaning data (e.g. the pre-0.3.2
    ``repos.dependabot_prs`` that predates its rename to ``bot_prs``)."""
    inspector = inspect(sync_conn)
    orphans: list[tuple[str, str]] = []
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        model_cols = {c.name for c in table.columns}
        db_cols = {c["name"] for c in inspector.get_columns(table.name)}
        orphans.extend((table.name, col) for col in sorted(db_cols - model_cols))
    return orphans


def _stamp_head(sync_conn: Connection) -> None:
    """Stamp head on THIS connection, inside its transaction (``command.stamp`` would open a
    second connection and commit separately, so an interruption could leave a database
    reconciled but unstamped, or stamped but unreconciled)."""
    MigrationContext.configure(sync_conn).stamp(_script_directory(), "head")


def _create_and_stamp(sync_conn: Connection) -> None:
    """Fresh database: every table plus the head stamp, as one transaction."""
    create_absent_tables(sync_conn)
    _stamp_head(sync_conn)


def _reconcile_and_stamp(sync_conn: Connection) -> None:
    """Legacy (pre-Alembic) database: additive reconcile, backfill, guard, stamp — atomically.

    The ``is_demo`` backfill runs unconditionally: every credential-less connection in a
    database that was never stamped was served by the simulator, so it is demo whether or
    not an earlier, interrupted start already added the column (spec 007 FR-008). The
    orphan guard raises inside the transaction, so a refused database is left untouched.
    """
    create_absent_tables(sync_conn)  # any wholly-absent tables (additive)
    _reconcile_columns(sync_conn)
    _backfill_is_demo(sync_conn)
    orphans = _orphan_columns(sync_conn)
    if orphans:
        cols = ", ".join(f"{t}.{c}" for t, c in orphans)
        raise SchemaMigrationError(
            "Refusing to auto-manage a database with columns the current models do not "
            f"define ({cols}). This is a rename/drop that additive reconciliation cannot "
            "heal without orphaning data — e.g. the pre-0.3.2 'repos.dependabot_prs' → "
            "'bot_prs' rename. Migrate manually: back up the database, apply the "
            "equivalent change, then run `alembic stamp head`."
        )
    _stamp_head(sync_conn)


def _write_pre_migration_backup(db_file: Path, from_revision: str) -> Path:
    """Copy the database with SQLite's online backup API before any schema change.

    Written to a temporary name, integrity-checked, then renamed, so a crash never leaves a
    partial file under the final name. Any failure raises: startup must not migrate a
    database it could not first copy (spec 007 FR-007).
    """
    backups = db_file.parent / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    dest = backups / f"hangar-pre-migration-{from_revision}-{stamp}.db"
    partial = dest.with_name(dest.name + ".partial")
    src = sqlite3.connect(f"{db_file.resolve().as_uri()}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(partial)
        try:
            src.backup(dst)
            check = dst.execute("PRAGMA integrity_check").fetchone()
        finally:
            dst.close()
    finally:
        src.close()
    if not check or check[0] != "ok":
        partial.unlink(missing_ok=True)
        raise SchemaMigrationError(f"pre-migration backup failed its integrity check: {check}")
    os.replace(partial, dest)
    return dest


@asynccontextmanager
async def _migration_lock(engine: AsyncEngine) -> AsyncIterator[None]:
    """Serialize the migration critical section across replicas.

    Postgres takes a session-level advisory lock (blocking, so a second replica waits rather
    than racing); SQLite is single-node and needs none.
    """
    if engine.dialect.name != "postgresql":
        yield
        return
    async with engine.connect() as conn:
        await conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": _MIGRATION_LOCK_KEY})
        try:
            yield
        finally:
            await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _MIGRATION_LOCK_KEY})


# Failures reaching the database at all (as opposed to a failing migration step).
_UNAVAILABLE: tuple[type[BaseException], ...] = (DBAPIError, OSError, TimeoutError)


def _unavailable_reason(exc: BaseException) -> str:
    orig = getattr(exc, "orig", None)
    reason = str(orig if orig is not None else exc) or type(exc).__name__
    return reason.splitlines()[0][:300]


async def apply_migrations() -> None:
    """Bring the database to the current schema at startup, under Alembic management.

    Fail-closed: the app refuses to serve rather than run on a half-migrated schema.

    * The database cannot be reached (unopenable file, lock held elsewhere, refused or
      unresolvable server) → :class:`DatabaseUnavailableError`, nothing attempted.
    * **fresh** (no app tables) → create_all + stamp head, one transaction.
    * **legacy** (a ``create_all`` database with no ``alembic_version``, e.g. v0.3.11) →
      pre-migration backup, then additive reconcile + ``is_demo`` backfill + orphan guard +
      stamp head, one transaction.
    * **managed** below head → pre-migration backup, then ``alembic upgrade head`` (one
      transaction, explicit ``BEGIN`` on SQLite via ``env.py``); at head → nothing.
    * **managed** at a revision this image does not know (a newer image wrote it) →
      :class:`SchemaMigrationError`; an image-only downgrade is never attempted.

    Every failure after the database was reached is a :class:`SchemaMigrationError` and
    leaves the database as it was. Concurrent Postgres replicas serialize via an advisory
    lock. SQLite pre-migration backups go to ``<db dir>/backups/``.
    """
    from hangar.persistence import models  # noqa: F401 — register tables on Base.metadata

    url = get_settings().effective_database_url
    engine = _migration_engine(url)
    try:
        await _probe(engine, url)
        async with _migration_lock(engine):
            # Re-read under the lock (another replica may have migrated meanwhile). A database
            # that became unreachable since the probe is still "unavailable", not a failure.
            state, current = await _probe(engine, url)
            await _migrate(engine, url, state, current)
    finally:
        await engine.dispose()


async def _probe(engine: AsyncEngine, url: str) -> tuple[str, str | None]:
    """Open the database and classify it; any failure to reach it is "unavailable"."""
    try:
        async with engine.connect() as conn:
            return await conn.run_sync(_inspect_state)
    except _UNAVAILABLE as exc:
        raise DatabaseUnavailableError(
            f"cannot open the database {_safe_url(url)}: {_unavailable_reason(exc)}"
        ) from exc


async def _migrate(engine: AsyncEngine, url: str, state: str, current: str | None) -> None:
    script = _script_directory()
    head = script.get_current_head()
    db_file = sqlite_file(url)

    if state == "managed":
        if current == head:
            log.info("schema.migrate.current", state=state, revision=current)
            return
        known = {rev.revision for rev in script.walk_revisions()}
        if current is not None and current not in known:
            raise SchemaMigrationError(
                f"The database is at schema revision '{current}', which this image does not "
                f"know (its newest is '{head}'): a newer Hangar wrote it. An image-only "
                "downgrade is unsafe. Restore the backup taken before the upgrade and start "
                "the image that wrote it, or run the newer image again "
                "(docs/operations/upgrade-rollback.md)."
            )

    from_revision = current or "pre-alembic"
    if state != "fresh" and db_file is not None:
        try:
            path = await asyncio.to_thread(_write_pre_migration_backup, db_file, from_revision)
        except SchemaMigrationError:
            raise
        except Exception as exc:  # noqa: BLE001 - any failure to copy refuses the migration
            raise SchemaMigrationError(
                f"could not write the pre-migration backup next to {db_file} "
                f"({type(exc).__name__}: {exc}); refusing to migrate without one"
            ) from exc
        log.info("schema.migrate.backup", path=str(path), from_revision=from_revision)

    try:
        if state == "managed":
            log.info("schema.migrate.upgrade", state=state, from_revision=current, to_revision=head)
            await asyncio.to_thread(_run_alembic, "upgrade")
        elif state == "fresh":
            log.info("schema.migrate.fresh", state=state, to_revision=head)
            async with engine.begin() as conn:
                await conn.run_sync(_create_and_stamp)
        else:
            log.info("schema.migrate.legacy_reconcile", state=state, to_revision=head)
            async with engine.begin() as conn:
                await conn.run_sync(_reconcile_and_stamp)
    except SchemaMigrationError:
        raise
    except Exception as exc:  # noqa: BLE001 - every step failure fails closed, rolled back
        raise SchemaMigrationError(
            f"schema migration ({state} → {head}) failed and was rolled back: "
            f"{type(exc).__name__}: {_unavailable_reason(exc)}"
        ) from exc
    log.info("schema.migrate.complete", state=state, to_revision=head)


async def reset_engine() -> None:
    """Dispose engine/sessionmaker (used by tests switching DB URLs)."""
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _sessionmaker = None
