"""Shared helpers for the spec 007 upgrade/recovery tests.

``fixtures/v0_3_11_seeded.sql`` is a real v0.3.11 database (generated from the v0.3.11 source
by ``scripts/ops/make_legacy_fixture.py``): pre-Alembic, with demo and live connections, a
repo selection, cached findings, suppressions, captured and pending pull requests, a policy
change and audit entries. ``fixtures/v0_4_0_seeded.sql`` is the same state written by the real
v0.4.0 code, the first Alembic-managed release (generated the same way, ``--release v0.4.0``),
and ``fixtures/v0_5_0_seeded.sql`` the same state written by the real v0.5.0 code, the first
release past the spec 018 applicability migration (``--release v0.5.0``).
"""

from __future__ import annotations

import asyncio
import importlib.util
import sqlite3
import threading
from pathlib import Path
from types import ModuleType

import pytest

from hangar.config import Settings, set_settings
from hangar.persistence.db import reset_engine

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "v0_3_11_seeded.sql"
FIXTURE_V0_4_0 = Path(__file__).resolve().parent / "fixtures" / "v0_4_0_seeded.sql"
FIXTURE_V0_5_0 = Path(__file__).resolve().parent / "fixtures" / "v0_5_0_seeded.sql"
# The fixture's credentials are encrypted under this passphrase (folded into a Fernet key).
FIXTURE_KEY = "rehearsal-fixture-passphrase-not-a-secret-0001"
LIVE_ID = "gh-rehearsal-org"
DEMO_IDS = ("gh-main", "gh-labs", "gitea")
REPO_ROOT = Path(__file__).resolve().parents[2]


def load_fixture(path: Path, fixture: Path = FIXTURE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(fixture.read_text())
    conn.close()
    return path


def use_database(
    monkeypatch: pytest.MonkeyPatch, path: Path, *, key: str | None = FIXTURE_KEY, **env: str
) -> None:
    """Point settings and the cached request engine at ``path``."""
    monkeypatch.setenv("HANGAR_DATABASE_URL", f"sqlite+aiosqlite:///{path}")
    monkeypatch.setenv("HANGAR_SEED_DEMO_DATA", "false")
    if key is None:
        monkeypatch.delenv("HANGAR_SECRET_KEY", raising=False)
    else:
        monkeypatch.setenv("HANGAR_SECRET_KEY", key)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    set_settings(Settings())
    _reset_engine()


def _reset_engine() -> None:
    """Drop the cached engine from sync or async test code (on a private loop and thread)."""
    thread = threading.Thread(target=lambda: asyncio.run(reset_engine()))
    thread.start()
    thread.join()


def table_counts(path: Path) -> dict[str, int]:
    conn = sqlite3.connect(path)
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
    finally:
        conn.close()


def app_counts(path: Path) -> dict[str, int]:
    """Row counts of the application tables (excluding Alembic's bookkeeping)."""
    return {t: n for t, n in table_counts(path).items() if t != "alembic_version"}


def revision(path: Path) -> str | None:
    conn = sqlite3.connect(path)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='alembic_version'").fetchone():
            return None
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def columns(path: Path, table: str) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
    finally:
        conn.close()


def ops_module(name: str) -> ModuleType:
    """Load ``scripts/ops/<name>.py`` (operator scripts are not a package) with its siblings
    importable."""
    import sys

    qualified = f"hangar_ops_{name}"
    if qualified in sys.modules:  # one copy, so its exception classes are the same everywhere
        return sys.modules[qualified]
    ops = REPO_ROOT / "scripts" / "ops"
    sys.path.insert(0, str(ops))
    try:
        spec = importlib.util.spec_from_file_location(qualified, ops / f"{name}.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[qualified] = module  # dataclasses resolve their module while defining
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules[qualified]
            raise
        return module
    finally:
        sys.path.remove(str(ops))


def backup_tool() -> ModuleType:
    script = REPO_ROOT / "scripts" / "ops" / "hangar_backup.py"
    spec = importlib.util.spec_from_file_location("hangar_backup", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
