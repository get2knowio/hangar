"""Container-startup migrations (issue #50).

``apply_migrations`` classifies the database and brings it to head under Alembic
management, replacing the old unconditional ``ensure_schema``:

* **fresh** install → ``create_all`` + ``stamp head``,
* **legacy** ``create_all`` database (no ``alembic_version``) → additive reconcile then
  ``stamp head``, guarded against non-additive drift (fails closed),
* **managed** database → ``alembic upgrade head`` (renames/drops/type-changes apply),

and startup fails loudly on any migration error rather than serving a half-migrated schema.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import event, inspect, text
from sqlalchemy.engine import Connection, Engine

from hangar.config import get_settings
from hangar.persistence.db import (
    SchemaMigrationError,
    _alembic_config,
    apply_migrations,
    create_all,
    get_engine,
    reset_engine,
)
from tests.recovery_helpers import columns, load_fixture, revision, table_counts, use_database

HEAD = "a1d5e7c3f9b2"
PRE_RENAME = "b7c8d9e0f1a2"  # down_revision of the dependabot_prs -> bot_prs rename


async def _alembic_version() -> str | None:
    def _read(sync_conn: Connection) -> str | None:
        if not inspect(sync_conn).has_table("alembic_version"):
            return None
        return sync_conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()

    async with get_engine().connect() as conn:
        return await conn.run_sync(_read)


async def _has_column(table: str, col: str) -> bool:
    def _check(sync_conn: Connection) -> bool:
        insp = inspect(sync_conn)
        if not insp.has_table(table):
            return False
        return col in {c["name"] for c in insp.get_columns(table)}

    async with get_engine().connect() as conn:
        return await conn.run_sync(_check)


def _insert_pre_rename_repo(sync_conn: Connection, bot_pr_count: int) -> None:
    """Insert one repos row into the historical (pre-rename) schema, setting dependabot_prs.

    Introspects the table so it stays valid whatever the exact NOT NULL set was at that
    revision — supplying a type-appropriate value for every required column.
    """
    values: dict[str, object] = {}
    for c in inspect(sync_conn).get_columns("repos"):
        name = c["name"]
        if name == "dependabot_prs":
            values[name] = bot_pr_count
            continue
        if c.get("nullable", True):
            continue  # optional — leave it NULL
        type_ = str(c["type"]).upper()
        if name == "id":
            values[name] = "r1"
        elif "INT" in type_:
            values[name] = 0
        elif "JSON" in type_:
            values[name] = "[]"
        else:  # VARCHAR / TEXT / etc.
            values[name] = "x"
    columns = ", ".join(values)
    placeholders = ", ".join(f":{k}" for k in values)
    sync_conn.execute(text(f"INSERT INTO repos ({columns}) VALUES ({placeholders})"), values)


async def test_fresh_database_converges_to_head() -> None:
    """No app tables → create_all + stamp head, so the DB is queryable and Alembic-managed."""
    await apply_migrations()
    assert await _alembic_version() == HEAD
    assert await _has_column("repos", "bot_prs")


async def test_legacy_create_all_db_is_stamped_to_head() -> None:
    """A create_all DB (current schema, no alembic_version) is reconciled then stamped."""
    await create_all()
    assert await _alembic_version() is None  # not yet under Alembic management
    await apply_migrations()
    assert await _alembic_version() == HEAD


async def test_legacy_db_with_pre_rename_column_fails_closed() -> None:
    """The orphan guard refuses to stamp a DB carrying a pre-rename column (data-loss risk).

    Reproduces a v0.1.0–v0.3.1 install: its create_all DB carried ``dependabot_prs``, which a
    later create_all/reconcile left orphaned alongside the new ``bot_prs``. Stamping head here
    would falsely declare the rename applied while the real counts sit in the orphan column.
    """
    await create_all()
    async with get_engine().begin() as conn:
        await conn.execute(text("ALTER TABLE repos ADD COLUMN dependabot_prs INTEGER"))

    with pytest.raises(SchemaMigrationError, match="dependabot_prs"):
        await apply_migrations()

    assert await _alembic_version() is None  # guard did not stamp — left for manual repair


async def test_managed_db_applies_rename_preserving_data() -> None:
    """A managed DB runs real migrations on upgrade: the rename carries data across."""
    # Build the genuine historical schema at the rename's parent revision.
    await asyncio.to_thread(command.upgrade, _alembic_config(), PRE_RENAME)
    assert await _alembic_version() == PRE_RENAME
    assert await _has_column("repos", "dependabot_prs")

    async with get_engine().begin() as conn:
        await conn.run_sync(_insert_pre_rename_repo, 7)

    await apply_migrations()  # managed → upgrade head

    assert await _alembic_version() == HEAD
    assert await _has_column("repos", "bot_prs")
    assert not await _has_column("repos", "dependabot_prs")
    async with get_engine().connect() as conn:
        carried = (await conn.execute(text("SELECT bot_prs FROM repos WHERE id = 'r1'"))).scalar()
    assert carried == 7  # count preserved across the column rename


async def test_migration_error_fails_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failing migration propagates so startup aborts rather than serving a broken schema.

    The database starts below head (at head there is nothing to run, spec 007); the failure
    surfaces as a SchemaMigrationError that still carries the original cause.
    """
    await asyncio.to_thread(command.upgrade, _alembic_config(), PRE_RENAME)

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("migration exploded")

    monkeypatch.setattr(command, "upgrade", _boom)
    with pytest.raises(SchemaMigrationError, match="migration exploded"):
        await apply_migrations()  # managed below head → upgrade → boom must propagate
    assert await _alembic_version() == PRE_RENAME


# --- spec 007: atomic startup migration, pre-migration backup, newer-revision refusal ------


def _db_path() -> Path:
    from hangar.persistence.db import sqlite_file

    path = sqlite_file(get_settings().effective_database_url)
    assert path is not None
    return path


async def test_fresh_database_takes_no_pre_migration_backup() -> None:
    await apply_migrations()
    assert not (_db_path().parent / "backups").exists()


async def test_legacy_failure_rolls_back_every_ddl_statement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interruption after the reconcile's ALTERs leaves the v0.3.11 schema untouched.

    Without an explicit BEGIN, sqlite3 autocommits each ALTER, so a start killed between the
    reconcile and the stamp left ``is_demo`` added but never backfilled (spec 007 R2).
    """
    db = load_fixture(tmp_path / "legacy" / "hangar.db")
    use_database(monkeypatch, db)
    before = table_counts(db)
    from hangar.persistence import db as db_module

    def _interrupt(_conn: Connection) -> None:
        raise RuntimeError("interrupted before the stamp")

    monkeypatch.setattr(db_module, "_stamp_head", _interrupt)
    with pytest.raises(SchemaMigrationError, match="rolled back"):
        await apply_migrations()

    assert revision(db) is None
    assert "is_demo" not in columns(db, "connections")
    assert "evaluated" not in columns(db, "repos")
    assert table_counts(db) == before

    monkeypatch.undo()
    use_database(monkeypatch, db)
    await apply_migrations()  # the retry converges
    assert revision(db) == HEAD
    flags = dict(sqlite3.connect(db).execute("SELECT id, is_demo FROM connections").fetchall())
    assert flags == {"gh-main": 1, "gh-labs": 1, "gitea": 1, "gh-rehearsal-org": 0}


async def test_legacy_backfill_is_idempotent_after_an_old_partial_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database an older build left with ``is_demo`` added but not backfilled heals."""
    db = load_fixture(tmp_path / "legacy" / "hangar.db")
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE connections ADD COLUMN is_demo BOOLEAN DEFAULT 0 NOT NULL")
    conn.commit()
    conn.close()
    use_database(monkeypatch, db)
    await apply_migrations()
    flags = dict(sqlite3.connect(db).execute("SELECT id, is_demo FROM connections").fetchall())
    assert flags == {"gh-main": 1, "gh-labs": 1, "gitea": 1, "gh-rehearsal-org": 0}


async def test_managed_failure_rolls_back_to_the_starting_revision() -> None:
    """A failure in a LATER revision undoes the earlier ones applied in the same run."""
    await asyncio.to_thread(command.upgrade, _alembic_config(), PRE_RENAME)
    async with get_engine().begin() as conn:
        await conn.run_sync(_insert_pre_rename_repo, 3)
    await reset_engine()

    def _fail_late(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        # The LAST revision's DDL: by then the rename, suppressions and is_demo revisions
        # have run in the same transaction and must all be undone.
        if statement.lstrip().upper().startswith("ALTER") and "evaluated" in statement:
            raise RuntimeError("disk vanished mid-upgrade")

    event.listen(Engine, "before_cursor_execute", _fail_late)
    try:
        with pytest.raises(SchemaMigrationError, match="disk vanished"):
            await apply_migrations()
    finally:
        event.remove(Engine, "before_cursor_execute", _fail_late)

    assert await _alembic_version() == PRE_RENAME
    assert await _has_column("repos", "dependabot_prs")  # the rename was rolled back too
    assert not await _has_column("repos", "bot_prs")
    async with get_engine().connect() as conn:
        kept = (await conn.execute(text("SELECT dependabot_prs FROM repos"))).scalar()
    assert kept == 3
    backups = list((_db_path().parent / "backups").glob(f"hangar-pre-migration-{PRE_RENAME}-*"))
    assert len(backups) == 1

    await reset_engine()
    await apply_migrations()  # retry without the fault
    assert await _alembic_version() == HEAD


async def test_newer_revision_is_refused_with_the_rollback_procedure() -> None:
    await apply_migrations()
    async with get_engine().begin() as conn:
        await conn.execute(text("UPDATE alembic_version SET version_num = 'ffffffffffff'"))
    await reset_engine()
    with pytest.raises(SchemaMigrationError, match="does not know") as info:
        await apply_migrations()
    assert "upgrade-rollback.md" in str(info.value)
    assert await _alembic_version() == "ffffffffffff"


async def test_unwritable_backup_location_refuses_to_migrate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = load_fixture(tmp_path / "legacy" / "hangar.db")
    (db.parent / "backups").write_text("not a directory")
    use_database(monkeypatch, db)
    with pytest.raises(SchemaMigrationError, match="pre-migration backup"):
        await apply_migrations()
    assert revision(db) is None
    assert "is_demo" not in columns(db, "connections")


async def test_readonly_database_fails_closed_and_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The packaged 'interrupted migration' fault: the migration cannot write."""
    if os.geteuid() == 0:
        pytest.skip("root ignores file permissions; covered by the packaged rehearsal")
    db = load_fixture(tmp_path / "legacy" / "hangar.db")
    db.chmod(0o444)
    use_database(monkeypatch, db)
    try:
        with pytest.raises(SchemaMigrationError):
            await apply_migrations()
    finally:
        db.chmod(0o644)
    assert revision(db) is None
