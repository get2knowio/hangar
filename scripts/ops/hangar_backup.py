#!/usr/bin/env python3
"""Consistent backup, verification and restore of Hangar's SQLite database (spec 007).

Standard library only, so the same file runs on an operator host, on a CI runner and inside
ANY Hangar image, including releases that predate this tool (v0.3.11)::

    docker exec -i hangar python - create --db /data/hangar.db \\
        --out /data/backups/hangar-20261215T120000Z.db < scripts/ops/hangar_backup.py

Commands (each prints one JSON document on stdout; exit 0 ok, 1 refused/failed, 2 usage):

    create  --db PATH --out PATH          online backup + integrity check + manifest
    verify  --backup PATH                 integrity check + manifest checksum
    restore --backup PATH --db PATH [--replace]
    inspect --db PATH                     revision, row counts, integrity, content digest (read-only;
                                          a hot journal is replayed into a private copy only)

The backup holds the encrypted credentials but never the key (HANGAR_SECRET_KEY), which this
tool does not read. Contract: specs/007-upgrade-backup-recovery/contracts/backup-tool.md.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

FORMAT = "hangar-backup/1"
ENCRYPTION_NOTE = (
    "Contains provider credentials encrypted under HANGAR_SECRET_KEY. The key is NOT in this "
    "backup: store it separately; without it the credentials cannot be recovered."
)


SIDE_FILES = ("-journal", "-wal", "-shm")


class Refused(Exception):
    """An operation the tool will not perform (exit 1)."""


def _utc_stamp() -> str:
    return _dt.datetime.now(_dt.UTC).strftime("%Y%m%dT%H%M%SZ")


def _now_iso() -> str:
    return _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds")


def _read_only(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise Refused(f"no database file at {path}")
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _describe(conn: sqlite3.Connection) -> dict:
    """Schema revision, per-table row counts and integrity of an open database."""
    tables = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        )
    ]
    counts = {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
    revision = None
    if "alembic_version" in tables:
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        revision = row[0] if row else None
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    return {"schema_revision": revision, "counts": counts, "integrity": integrity}


def _copy(src: sqlite3.Connection, dest: Path) -> dict:
    """Online-backup ``src`` into a new file ``dest`` and describe the copy."""
    out = sqlite3.connect(dest)
    try:
        src.backup(out)
        return _describe(out)
    finally:
        out.close()


def create(db: Path, out: Path) -> dict:
    if out.exists():
        raise Refused(f"{out} already exists; choose a new name (backups are never overwritten)")
    out.parent.mkdir(parents=True, exist_ok=True)
    partial = out.with_name(out.name + ".partial")
    partial.unlink(missing_ok=True)
    src = _read_only(db)
    try:
        info = _copy(src, partial)
    finally:
        src.close()
    if info["integrity"] != "ok":
        partial.unlink(missing_ok=True)
        raise Refused(f"the copy failed its integrity check: {info['integrity']}")
    os.replace(partial, out)
    manifest = {
        "format": FORMAT,
        "created_at": _now_iso(),
        "source": str(db),
        "file": out.name,
        "bytes": out.stat().st_size,
        "sha256": _sha256(out),
        "schema_revision": info["schema_revision"],
        "counts": info["counts"],
        "integrity": info["integrity"],
        "encryption_note": ENCRYPTION_NOTE,
    }
    _manifest_path(out).write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def _manifest_path(backup: Path) -> Path:
    return backup.with_name(backup.name + ".json")


def verify(backup: Path) -> dict:
    conn = _read_only(backup)
    try:
        info = _describe(conn)
    finally:
        conn.close()
    sha = _sha256(backup)
    problems = []
    if info["integrity"] != "ok":
        problems.append(f"integrity check: {info['integrity']}")
    manifest_file = _manifest_path(backup)
    manifest = None
    if manifest_file.is_file():
        manifest = json.loads(manifest_file.read_text())
        if manifest.get("sha256") != sha:
            problems.append("checksum does not match the manifest (file changed or truncated)")
        if manifest.get("counts") not in (None, info["counts"]):
            problems.append("row counts do not match the manifest")
    result = {
        "ok": not problems,
        "backup": str(backup),
        "sha256": sha,
        "manifest": manifest is not None,
        "schema_revision": info["schema_revision"],
        "counts": info["counts"],
        "problems": problems,
    }
    return result


def restore(backup: Path, db: Path, replace: bool) -> dict:
    checked = verify(backup)
    if not checked["ok"]:
        raise Refused(f"backup failed verification: {'; '.join(checked['problems'])}")
    # A stale rollback journal or WAL left beside the target would be replayed into the
    # restored file on its first open and corrupt it, so they move aside with the database.
    side = [db, *(db.with_name(db.name + s) for s in SIDE_FILES)]
    present = [p for p in side if p.exists()]
    moved: list[str] = []
    if present and not replace:
        raise Refused(
            f"{db} (or its -journal/-wal/-shm) already exists; stop Hangar and pass --replace to move "
            "the current database aside, or restore into an empty volume"
        )
    db.parent.mkdir(parents=True, exist_ok=True)
    tmp = db.with_name(db.name + ".restoring")
    tmp.unlink(missing_ok=True)
    src = _read_only(backup)
    try:
        info = _copy(src, tmp)
    finally:
        src.close()
    if info["integrity"] != "ok" or info["counts"] != checked["counts"]:
        tmp.unlink(missing_ok=True)
        raise Refused("the restored copy does not match the backup; nothing was replaced")
    stamp = _utc_stamp()
    for path in present:
        aside = path.with_name(f"{path.name}.replaced-{stamp}")
        os.replace(path, aside)
        moved.append(str(aside))
    os.replace(tmp, db)
    return {
        "restored": str(db),
        "from": str(backup),
        "schema_revision": info["schema_revision"],
        "counts": info["counts"],
        "replaced": moved,
    }


def _inspect_open(conn: sqlite3.Connection, db: Path, hot_journal: bool) -> dict:
    # A digest of the logical content (schema + rows), independent of page layout: two
    # databases with the same digest hold exactly the same data.
    content = hashlib.sha256("\n".join(conn.iterdump()).encode()).hexdigest()
    return {"db": str(db), **_describe(conn), "content_sha256": content, "hot_journal": hot_journal}


def inspect(db: Path) -> dict:
    """Describe ``db`` without changing it.

    A process killed mid-write leaves a hot rollback journal, which a read-only connection
    cannot replay. The committed state is then read from a private copy of the database and
    its journal (SQLite rolls the COPY back on open); the original files are never written.
    """
    journal = db.with_name(db.name + "-journal")
    try:
        conn = _read_only(db)
        try:
            return _inspect_open(conn, db, hot_journal=False)
        finally:
            conn.close()
    except sqlite3.OperationalError:
        if not journal.is_file():
            raise
    with tempfile.TemporaryDirectory(prefix="hangar-inspect-") as tmp:
        copy = Path(tmp) / db.name
        shutil.copyfile(db, copy)
        shutil.copyfile(journal, copy.with_name(copy.name + "-journal"))
        conn = sqlite3.connect(copy)
        try:
            return _inspect_open(conn, db, hot_journal=True)
        finally:
            conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hangar_backup", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("create")
    p.add_argument("--db", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("verify")
    p.add_argument("--backup", type=Path, required=True)
    p = sub.add_parser("restore")
    p.add_argument("--backup", type=Path, required=True)
    p.add_argument("--db", type=Path, required=True)
    p.add_argument("--replace", action="store_true")
    p = sub.add_parser("inspect")
    p.add_argument("--db", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            result = create(args.db, args.out)
        elif args.command == "verify":
            result = verify(args.backup)
        elif args.command == "restore":
            result = restore(args.backup, args.db, args.replace)
        else:
            result = inspect(args.db)
    except (Refused, sqlite3.Error, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        print(f"hangar_backup: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    if args.command == "verify" and not result["ok"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
