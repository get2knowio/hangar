"""Startup failure signals: unavailable database, failed migration, wrong key (spec 007 US3).

Each fault must stop startup with a NAMED signal (or, for a wrong key, start and say so),
leave the database as it was, and recover on a clean retry.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from hangar.persistence.db import (
    DatabaseUnavailableError,
    SchemaMigrationError,
    apply_migrations,
)
from tests.recovery_helpers import LIVE_ID, load_fixture, revision, table_counts, use_database


def _events(logs: list[dict], name: str) -> list[dict]:
    return [e for e in logs if e.get("event") == name]


async def test_unopenable_database_is_unavailable_not_a_migration_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_database(monkeypatch, tmp_path / "no" / "such" / "dir" / "hangar.db")
    with pytest.raises(DatabaseUnavailableError, match="unable to open database file"):
        await apply_migrations()
    assert not (tmp_path / "no").exists()


def test_unavailable_database_stops_startup_with_a_named_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hangar.main import create_app

    use_database(monkeypatch, tmp_path / "missing" / "hangar.db")
    app = create_app()
    with capture_logs() as logs, pytest.raises(DatabaseUnavailableError):
        with TestClient(app):
            pass
    (event,) = _events(logs, "startup.database_unavailable")
    assert "nothing was changed" in event["action"]
    assert not _events(logs, "hangar.started")


async def test_locked_database_is_unavailable_and_recovers_when_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = load_fixture(tmp_path / "hangar.db")
    digest = hashlib.sha256(db.read_bytes()).hexdigest()
    holder = sqlite3.connect(db, isolation_level=None, check_same_thread=False)
    holder.execute("BEGIN EXCLUSIVE")
    use_database(monkeypatch, db)
    try:
        with pytest.raises(DatabaseUnavailableError, match="locked"):
            await apply_migrations()
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert hashlib.sha256(db.read_bytes()).hexdigest() == digest
    assert not (db.parent / "backups").exists()

    await apply_migrations()  # the safe retry, once the other process lets go
    assert revision(db) is not None


async def test_database_lost_between_probe_and_lock_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Regression (spec 007 review): the re-read under the migration lock used to escape as a
    # raw driver error, so startup died with no named signal and no retry advice.
    import sqlalchemy.exc

    from hangar.persistence import db as db_module

    db = load_fixture(tmp_path / "hangar.db")
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    use_database(monkeypatch, db)
    real = db_module._inspect_state
    calls = {"n": 0}

    def flaky(sync_conn):  # noqa: ANN001, ANN202
        calls["n"] += 1
        if calls["n"] == 2:
            raise sqlalchemy.exc.OperationalError("SELECT 1", {}, Exception("database is locked"))
        return real(sync_conn)

    monkeypatch.setattr(db_module, "_inspect_state", flaky)
    with pytest.raises(DatabaseUnavailableError, match="database is locked"):
        await apply_migrations()
    assert calls["n"] == 2
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    assert not (tmp_path / "backups").exists()


async def test_unavailable_message_never_contains_a_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("asyncpg")
    monkeypatch.setenv("HANGAR_POSTGRES_HOST", "127.0.0.1")
    monkeypatch.setenv("HANGAR_POSTGRES_PORT", "1")
    monkeypatch.setenv("HANGAR_POSTGRES_PASSWORD", "pw-that-must-not-leak")
    from hangar.config import Settings, set_settings

    set_settings(Settings())
    with pytest.raises(DatabaseUnavailableError) as info:
        await apply_migrations()
    assert "pw-that-must-not-leak" not in str(info.value)
    assert "***" in str(info.value)


def test_failed_migration_stops_startup_with_a_named_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hangar.main import create_app
    from hangar.persistence import db as db_module

    db = load_fixture(tmp_path / "hangar.db")
    before = table_counts(db)
    use_database(monkeypatch, db)

    def _interrupt(_conn: object) -> None:
        raise RuntimeError("power cut")

    monkeypatch.setattr(db_module, "_stamp_head", _interrupt)
    app = create_app()
    with capture_logs() as logs, pytest.raises(SchemaMigrationError):
        with TestClient(app):
            pass
    (event,) = _events(logs, "startup.migration_failed")
    assert "power cut" in event["reason"]
    assert "restore the pre-upgrade backup" in event["action"]
    assert revision(db) is None and table_counts(db) == before


def test_wrong_key_starts_reports_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hangar.main import create_app

    db = load_fixture(tmp_path / "hangar.db")
    use_database(monkeypatch, db)
    with TestClient(create_app()):
        pass  # upgrade with the right key first
    stored = (
        sqlite3.connect(db)
        .execute(
            "SELECT credential_ciphertext, webhook_secret_ciphertext FROM connections WHERE id = ?",
            (LIVE_ID,),
        )
        .fetchone()
    )

    wrong = Fernet.generate_key().decode()
    use_database(monkeypatch, db, key=wrong)
    app = create_app()
    with capture_logs() as logs, TestClient(app) as client:
        posture = client.get("/api/v1/access").json()
        listing = client.get(f"/api/v1/providers/{LIVE_ID}/repos")
        demo = client.get("/api/v1/repos/gh-main/hangar")
    (event,) = _events(logs, "startup.credentials_unreadable")
    assert event["count"] == 1
    assert wrong not in repr(logs)
    assert posture["credentials"]["unreadable"] == 1
    assert "unreadable-credentials" in {w["code"] for w in posture["warnings"]}
    assert listing.status_code == 409
    assert "HANGAR_SECRET_KEY" in listing.json()["detail"]
    assert demo.status_code == 200  # everything that needs no credential still serves

    # Nothing was re-encrypted or cleared under the wrong key.
    after = (
        sqlite3.connect(db)
        .execute(
            "SELECT credential_ciphertext, webhook_secret_ciphertext FROM connections WHERE id = ?",
            (LIVE_ID,),
        )
        .fetchone()
    )
    assert after == stored

    use_database(monkeypatch, db)  # the right key again
    with capture_logs() as logs, TestClient(create_app()) as client:
        assert client.get("/api/v1/access").json()["credentials"]["unreadable"] == 0
    assert not _events(logs, "startup.credentials_unreadable")


def test_backup_taken_while_serving_is_consistent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The online backup of a running instance sees whole transactions only."""
    from hangar.main import create_app
    from tests.recovery_helpers import backup_tool

    tool = backup_tool()
    db = load_fixture(tmp_path / "data" / "hangar.db")
    use_database(monkeypatch, db)
    with TestClient(create_app()) as client:
        stop = threading.Event()

        def remediate() -> None:
            for repo in ("dotfiles", "traefik-conf", "homelab-compose"):
                if stop.is_set():
                    return
                client.post(
                    f"/api/v1/repos/gh-main/{repo}/checks/branch_protection/remediate",
                    json={"kind": "settings_patch"},
                )

        worker = threading.Thread(target=remediate)
        worker.start()
        manifest = tool.create(db, tmp_path / "out" / "b.db")
        stop.set()
        worker.join()
    assert manifest["integrity"] == "ok"
    assert tool.verify(tmp_path / "out" / "b.db")["ok"]
