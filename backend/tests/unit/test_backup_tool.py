"""``scripts/ops/hangar_backup.py`` — consistent SQLite backup, verify and restore (spec 007).

Loaded by path (operator tooling, not the ``hangar`` package). Every case uses temp files.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import threading
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "ops" / "hangar_backup.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hangar_backup", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = _load()


def _make_db(path: Path, rows: int = 5, revision: str | None = "c05e7a1b9d42") -> Path:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE audit_log (id INTEGER PRIMARY KEY, result TEXT)")
    conn.execute("CREATE TABLE connections (id TEXT PRIMARY KEY, credential_ciphertext BLOB)")
    conn.executemany("INSERT INTO audit_log (result) VALUES (?)", [(f"r{i}",) for i in range(rows)])
    conn.execute("INSERT INTO connections VALUES ('c1', x'00ff')")
    if revision:
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
        conn.execute("INSERT INTO alembic_version VALUES (?)", (revision,))
    conn.commit()
    conn.close()
    return path


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict]:
    code = tool.main(argv)
    out = capsys.readouterr().out
    return code, json.loads(out)


def test_create_writes_verified_copy_and_secret_free_manifest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _make_db(tmp_path / "hangar.db")
    out = tmp_path / "backups" / "b.db"
    code, manifest = _run(["create", "--db", str(db), "--out", str(out)], capsys)
    assert code == 0
    assert out.is_file() and (tmp_path / "backups" / "b.db.json").is_file()
    assert manifest["format"] == "hangar-backup/1"
    assert manifest["schema_revision"] == "c05e7a1b9d42"
    assert manifest["counts"] == {"alembic_version": 1, "audit_log": 5, "connections": 1}
    assert manifest["integrity"] == "ok"
    assert len(manifest["sha256"]) == 64
    assert "key is NOT in this backup" in manifest["contains_secrets"]
    on_disk = json.loads((tmp_path / "backups" / "b.db.json").read_text())
    assert on_disk == manifest
    # The manifest never carries row contents (the ciphertext stays inside the database).
    assert "00ff" not in json.dumps(manifest).lower()


def test_pre_alembic_database_reports_no_revision(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _make_db(tmp_path / "hangar.db", revision=None)
    code, info = _run(["inspect", "--db", str(db)], capsys)
    assert code == 0 and info["schema_revision"] is None and info["integrity"] == "ok"


def test_create_refuses_to_overwrite(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = _make_db(tmp_path / "hangar.db")
    out = tmp_path / "b.db"
    out.write_bytes(b"existing")
    code, result = _run(["create", "--db", str(db), "--out", str(out)], capsys)
    assert code == 1 and "already exists" in result["error"]
    assert out.read_bytes() == b"existing"


def test_online_backup_is_consistent_under_a_concurrent_writer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _make_db(tmp_path / "hangar.db", rows=0)
    stop = threading.Event()

    def writer() -> None:
        conn = sqlite3.connect(db, timeout=30)
        n = 0
        while not stop.is_set() and n < 2000:
            # Two rows per transaction: a consistent copy always holds an even count.
            conn.execute("INSERT INTO audit_log (result) VALUES ('a')")
            conn.execute("INSERT INTO audit_log (result) VALUES ('b')")
            conn.commit()
            n += 1
        conn.close()

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        code, manifest = _run(["create", "--db", str(db), "--out", str(tmp_path / "b.db")], capsys)
    finally:
        stop.set()
        thread.join()
    assert code == 0
    assert manifest["counts"]["audit_log"] % 2 == 0


def test_verify_detects_a_changed_backup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _make_db(tmp_path / "hangar.db")
    out = tmp_path / "b.db"
    _run(["create", "--db", str(db), "--out", str(out)], capsys)
    conn = sqlite3.connect(out)
    conn.execute("DELETE FROM audit_log WHERE id = 1")
    conn.commit()
    conn.close()
    code, result = _run(["verify", "--backup", str(out)], capsys)
    assert code == 1 and not result["ok"]
    assert any("checksum" in p for p in result["problems"])


def test_restore_into_empty_target_matches_backup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _make_db(tmp_path / "hangar.db", rows=7)
    out = tmp_path / "b.db"
    _, manifest = _run(["create", "--db", str(db), "--out", str(out)], capsys)
    target = tmp_path / "clean" / "hangar.db"
    code, result = _run(["restore", "--backup", str(out), "--db", str(target)], capsys)
    assert code == 0
    assert result["counts"] == manifest["counts"]
    assert result["replaced"] == []
    _, inspected = _run(["inspect", "--db", str(target)], capsys)
    assert inspected["counts"] == manifest["counts"]


def test_restore_refuses_an_existing_database_without_replace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    backup_src = _make_db(tmp_path / "src.db", rows=3)
    out = tmp_path / "b.db"
    _run(["create", "--db", str(backup_src), "--out", str(out)], capsys)
    target = _make_db(tmp_path / "hangar.db", rows=9)
    before = target.read_bytes()
    code, result = _run(["restore", "--backup", str(out), "--db", str(target)], capsys)
    assert code == 1 and "--replace" in result["error"]
    assert target.read_bytes() == before


def test_restore_refuses_stray_wal_without_replace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "b.db"
    _run(["create", "--db", str(_make_db(tmp_path / "src.db")), "--out", str(out)], capsys)
    target = tmp_path / "vol" / "hangar.db"
    target.parent.mkdir()
    (target.parent / "hangar.db-wal").write_bytes(b"stale")
    code, _ = _run(["restore", "--backup", str(out), "--db", str(target)], capsys)
    assert code == 1 and not target.exists()


def test_restore_replace_moves_current_database_and_side_files_aside(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "b.db"
    _run(["create", "--db", str(_make_db(tmp_path / "src.db", rows=3)), "--out", str(out)], capsys)
    target = _make_db(tmp_path / "hangar.db", rows=9)
    (tmp_path / "hangar.db-shm").write_bytes(b"shm")
    code, result = _run(["restore", "--backup", str(out), "--db", str(target), "--replace"], capsys)
    assert code == 0
    assert result["counts"]["audit_log"] == 3
    assert len(result["replaced"]) == 2
    assert all(".replaced-" in p for p in result["replaced"])
    assert not (tmp_path / "hangar.db-shm").exists()
    old = next(
        p for p in result["replaced"] if p.endswith(tuple("0123456789Z")) and "-shm" not in p
    )
    assert sqlite3.connect(old).execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 9


def test_restore_refuses_a_backup_that_fails_verification(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "b.db"
    _run(["create", "--db", str(_make_db(tmp_path / "src.db")), "--out", str(out)], capsys)
    manifest = json.loads((tmp_path / "b.db.json").read_text())
    manifest["sha256"] = "0" * 64
    (tmp_path / "b.db.json").write_text(json.dumps(manifest))
    target = tmp_path / "clean" / "hangar.db"
    code, result = _run(["restore", "--backup", str(out), "--db", str(target)], capsys)
    assert code == 1 and "verification" in result["error"]
    assert not target.exists()


def test_inspect_never_modifies_the_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _make_db(tmp_path / "hangar.db")
    before = db.read_bytes()
    _run(["inspect", "--db", str(db)], capsys)
    assert db.read_bytes() == before


def test_missing_database_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, result = _run(["inspect", "--db", str(tmp_path / "nope.db")], capsys)
    assert code == 1 and "no database file" in result["error"]


def _leave_hot_journal(db: Path) -> None:
    """Kill a writer mid-transaction so ``db`` is left with a hot rollback journal."""
    import subprocess
    import sys

    code = (
        "import sqlite3, time\n"
        f"c = sqlite3.connect({str(db)!r}, isolation_level=None)\n"
        "c.execute('PRAGMA cache_size=1')\n"
        "c.execute('BEGIN')\n"
        "c.execute('DELETE FROM audit_log')\n"
        "for i in range(20000):\n"
        "    c.execute('INSERT INTO audit_log (result) VALUES (?)', ('x' * 200,))\n"
        "print('mid-write', flush=True)\n"
        "time.sleep(60)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    assert proc.stdout is not None and proc.stdout.readline().strip() == "mid-write"
    proc.kill()
    proc.wait()
    assert db.with_name(db.name + "-journal").is_file()


def test_inspect_reads_the_committed_state_behind_a_hot_journal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Regression (spec 007 review): a start killed mid-migration leaves a hot journal that a
    # read-only connection cannot replay, so inspect failed exactly when it was needed.
    db = _make_db(tmp_path / "hangar.db", rows=7)
    _leave_hot_journal(db)
    files = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    code, info = _run(["inspect", "--db", str(db)], capsys)
    assert code == 0
    assert info["hot_journal"] is True
    assert info["counts"]["audit_log"] == 7  # the uncommitted delete/inserts are not counted
    assert info["integrity"] == "ok"
    # The original database and its journal are untouched: recovery is left to the next start.
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == files


def test_restore_replace_moves_a_stale_journal_aside(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Regression (spec 007 review): a stale -journal left beside the restored file would be
    # replayed into it on first open and corrupt it.
    out = tmp_path / "b.db"
    _run(["create", "--db", str(_make_db(tmp_path / "src.db", rows=3)), "--out", str(out)], capsys)
    vol = tmp_path / "vol"
    vol.mkdir()
    target = _make_db(vol / "hangar.db", rows=9)
    _leave_hot_journal(target)
    code, _ = _run(["restore", "--backup", str(out), "--db", str(target)], capsys)
    assert code == 1  # refused without --replace, because of the database and its journal
    code, result = _run(["restore", "--backup", str(out), "--db", str(target), "--replace"], capsys)
    assert code == 0
    assert not (vol / "hangar.db-journal").exists()
    assert any("-journal.replaced-" in p for p in result["replaced"])
    conn = sqlite3.connect(target)
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 3


def test_restore_refuses_a_stray_journal_without_replace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "b.db"
    _run(["create", "--db", str(_make_db(tmp_path / "src.db")), "--out", str(out)], capsys)
    target = tmp_path / "vol" / "hangar.db"
    target.parent.mkdir()
    (target.parent / "hangar.db-journal").write_bytes(b"stale")
    code, result = _run(["restore", "--backup", str(out), "--db", str(target)], capsys)
    assert code == 1 and "-journal" in result["error"] and not target.exists()
