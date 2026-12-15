"""Alembic environment — async SQLAlchemy, schema owned by Hangar's ORM.

The database URL is read from ``HANGAR_DATABASE_URL`` (falling back to Hangar's
``Settings``), and the target metadata is ``hangar.persistence.db.Base.metadata``.
Importing ``hangar.persistence.models`` registers every table on that metadata so
autogenerate and ``create_all`` see the full schema.
"""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config
from sqlalchemy.pool import NullPool

# Import models so every table registers on Base.metadata.
from hangar.persistence import models  # noqa: F401
from hangar.persistence.db import Base, install_sqlite_transactional_ddl

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    # Resolve via Settings so migrations honor the same selection as the app: discrete
    # HANGAR_POSTGRES_* vars, else HANGAR_DATABASE_URL / the SQLite default.
    try:
        from hangar.config import get_settings

        return get_settings().effective_database_url
    except Exception:  # pragma: no cover - settings unavailable
        return (
            os.environ.get("HANGAR_DATABASE_URL")
            or config.get_main_option("sqlalchemy.url")
            or ""
        )


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (emit SQL, no DBAPI)."""
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,  # batch mode for SQLite ALTER support
        # Alembic assumes SQLite DDL is not transactional and commits per revision. With the
        # explicit BEGIN below it is, so run every pending revision in ONE transaction: a
        # failure anywhere returns the database to its starting revision (spec 007 FR-006).
        transactional_ddl=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """Run migrations in 'online' mode against an async engine."""
    configuration = config.get_section(config.config_ini_section) or {}
    url = _database_url()
    configuration["sqlalchemy.url"] = url
    connectable = async_engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=NullPool,
    )
    if url.startswith("sqlite"):
        # One real transaction for the whole upgrade, DDL included: an interrupted or failing
        # migration rolls back to the starting revision instead of leaving it half-applied
        # (spec 007 FR-006; the sqlite3 driver would otherwise autocommit each DDL statement).
        install_sqlite_transactional_ddl(connectable.sync_engine)

    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)

    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
