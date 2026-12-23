#!/usr/bin/env python3
"""Generate a seeded release fixture from the REAL code of that release (spec 007).

The hermetic upgrade tests start from these dumps, so each must be what that release actually
writes, not a hand-built approximation. This script imports a release's backend source from a
checkout of its tag, boots it in-process (demo seed on, its own schema setup), seeds the same
representative state the CI rehearsal seeds (``seeding.py``), stops it, enriches the cached
snapshots, and dumps the database as SQL. Three starting points are kept:

* ``v0.3.11`` — the last pre-Alembic (legacy) release:

      git worktree add --detach /tmp/v0311 v0.3.11
      python scripts/ops/make_legacy_fixture.py --release v0.3.11 \\
          --previous-src /tmp/v0311/backend/src --out backend/tests/fixtures/v0_3_11_seeded.sql

* ``v0.4.0`` — the first Alembic-managed release (its database is stamped):

      git worktree add --detach /tmp/v040 v0.4.0
      python scripts/ops/make_legacy_fixture.py --release v0.4.0 \\
          --previous-src /tmp/v040/backend/src --out backend/tests/fixtures/v0_4_0_seeded.sql

* ``v0.5.0`` — the first release past spec 018's applicability migration (stamped at it):

      git worktree add --detach /tmp/v050 v0.5.0
      python scripts/ops/make_legacy_fixture.py --release v0.5.0 \\
          --previous-src /tmp/v050/backend/src --out backend/tests/fixtures/v0_5_0_seeded.sql

Run it with the backend's virtualenv (each release's dependencies are a subset of the current
lockfile's). Wall-clock timestamps, Fernet ciphertexts and set ordering differ between runs;
the rows, revision and schema do not. The key is a fixture passphrase (Hangar folds it into a
Fernet key), never a real secret. The generator refuses a dump whose schema state is not the
release's own (a legacy release that wrote an Alembic stamp, or a managed release stamped at
another revision).
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

FIXTURE_KEY = "rehearsal-fixture-passphrase-not-a-secret-0001"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import seeding  # noqa: E402

# The releases a fixture can be generated for, with their access-mode env and Alembic revision.
STARTS = seeding.load_starts()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", choices=sorted(STARTS), default="v0.3.11")
    parser.add_argument(
        "--previous-src", type=Path, required=True, help="the release's backend/src"
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    src = args.previous_src.resolve()
    release = STARTS[args.release]
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "hangar.db"
        # The same selectors the rehearsal hands that release's container: the canonical one
        # (v0.3.11 ignores it) plus whatever the release itself reads.
        os.environ.pop("HANGAR_FORWARD_AUTH", None)
        os.environ.update(HANGAR_ACCESS_MODE="disabled", **release.env)
        os.environ.update(
            HANGAR_DATABASE_URL=f"sqlite+aiosqlite:///{db}",
            HANGAR_SECRET_KEY=FIXTURE_KEY,
            HANGAR_SEED_DEMO_DATA="true",
            HANGAR_HOST="127.0.0.1",
        )
        sys.path.insert(0, str(src))
        from fastapi.testclient import TestClient  # noqa: PLC0415

        import hangar  # noqa: PLC0415

        if not Path(hangar.__file__).resolve().is_relative_to(src):
            raise SystemExit(f"imported hangar from {hangar.__file__}, not {src}")
        from hangar.main import create_app  # noqa: PLC0415

        with TestClient(create_app()) as client:

            def call(method: str, path: str, body: object) -> tuple[int, object]:
                r = client.request(method, path, json=body)
                try:
                    return r.status_code, r.json()
                except ValueError:
                    return r.status_code, r.text

            seeded = seeding.seed_via_api(call)
        enriched = seeding.enrich_snapshots(db)

        conn = sqlite3.connect(db)
        stamped = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'alembic_version'"
        ).fetchone()
        written = (
            conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            if stamped
            else None
        )
        if written != release.revision:
            raise SystemExit(
                f"{args.release} left schema revision {written!r}, expected "
                f"{release.revision!r}; the fixture would not be that release's database"
            )
        dump = "\n".join(conn.iterdump())
        counts = {
            t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            for (t,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        }
        conn.close()

    describe = (
        "A pre-Alembic (legacy) Hangar database"
        if release.legacy
        else f"An Alembic-managed Hangar database (revision {release.revision})"
    )
    header = (
        f"-- GENERATED by scripts/ops/make_legacy_fixture.py from the {args.release} source. "
        "Do not edit.\n"
        f"-- {describe} with representative state (spec 007).\n"
        f"-- HANGAR_SECRET_KEY for its credentials: the fixture passphrase {FIXTURE_KEY!r}.\n"
        f"-- Row counts: {json.dumps(counts, sort_keys=True)}\n"
        f"-- Seeded: live connection {seeded['live_connection']}, enrichment {json.dumps(enriched)}\n"
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(header + dump + "\n")
    print(json.dumps({"out": str(args.out), "counts": counts}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
