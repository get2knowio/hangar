#!/usr/bin/env python3
"""Representative Hangar state for upgrade and recovery rehearsals (spec 007).

Used by ``scripts/ops/rehearse.py`` (against the real v0.3.11 image) and by
``scripts/ops/make_legacy_fixture.py`` (against the v0.3.11 source) so the CI rehearsal and
the hermetic fixture hold the same state. Standard library only.

Two halves:

* :func:`seed_via_api` drives a running instance's HTTP API — the operator's own path. On top
  of the demo seed (``HANGAR_SEED_DEMO_DATA=true``: 3 demo connections, 14 cached repos, 3
  audit rows) it adds a policy change, a live credentialed connection with a repo selection
  and a per-connection webhook secret, a repo selection on a demo connection, and a pending
  pull request with its audit entry.
* :func:`enrich_snapshots` writes what only a provider sync can produce and the offline demo
  never does: suppressions from a committed ``.hangar.json``, captured open pull requests, and
  a cached snapshot for the live connection whose repo name collides with a demo repo. It is
  run against the database file with the app stopped (``python - enrich --db PATH``).

Nothing here contacts a real provider: the live connection points at an unroutable host
(``*.invalid``) with a fake token, so its credential can be decrypted but never used.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

# (status, decoded JSON body or None)
Call = Callable[[str, str, Any], tuple[int, Any]]

LIVE_ID = "gh-rehearsal-org"  # the id v0.3.11 derives from the label
LIVE_CONNECTION = {
    "provider_type": "github",
    "label": "gh:rehearsal-org",
    "scope": "org",
    "owner": "rehearsal-org",
    "base_url": "https://github.rehearsal.invalid",
    # Fixture values, not secrets: the host does not exist and the token is not a token.
    "credential": "rehearsal-fixture-token-not-a-real-credential",
    "webhook_secret": "rehearsal-fixture-webhook-secret-not-real",
    "repo_allowlist": ["hangar", "api"],
    "writable": True,
}
DEMO_SELECTION = {"connection": "gh-labs", "repos": ["scorecard-exp", "webhook-lab"]}
PENDING_PR = {"connection": "gh-main", "repo": "hangar", "check": "license"}
SUPPRESSED = {"connection": "gh-main", "repo": "dotfiles", "check": "codeowners"}
CAPTURED_PRS = {"connection": "gh-main", "repo": "hangar"}


class SeedError(RuntimeError):
    pass


def _expect(status: int, body: Any, ok: tuple[int, ...], what: str) -> Any:
    if status not in ok:
        raise SeedError(f"{what}: HTTP {status}: {json.dumps(body)[:300]}")
    return body


def seed_via_api(call: Call) -> dict[str, Any]:
    """Seed through the API of a running instance; returns what was seeded."""
    catalog = _expect(*call("GET", "/api/v1/catalog", None), (200,), "read catalog")
    checks = [c["id"] for g in catalog.get("groups", []) for c in g.get("checks", [])]
    if "conventional" not in checks:
        raise SeedError("catalog has no 'conventional' check")
    _expect(
        *call("PATCH", "/api/v1/policy", {"check_id": "conventional", "enabled": False}),
        (200,),
        "policy change",
    )

    created = _expect(
        *call("POST", "/api/v1/providers", LIVE_CONNECTION), (200, 201), "add live connection"
    )
    live_id = created.get("id")
    if live_id != LIVE_ID:
        raise SeedError(f"live connection id is {live_id!r}, expected {LIVE_ID!r}")

    sel = DEMO_SELECTION
    _expect(
        *call("PUT", f"/api/v1/providers/{sel['connection']}/repos", {"repos": sel["repos"]}),
        (200,),
        "demo repo selection",
    )

    pr = PENDING_PR
    remediated = _expect(
        *call(
            "POST",
            f"/api/v1/repos/{pr['connection']}/{pr['repo']}/checks/{pr['check']}/remediate",
            {"kind": "config_pr"},
        ),
        (200,),
        "open pending PR",
    )
    if remediated.get("state") not in {"open", "pr_open", "pending"}:
        raise SeedError(f"remediation did not leave a pending PR: {remediated}")
    return {"live_connection": live_id, "remediation": remediated}


def enrich_snapshots(db: Path) -> dict[str, int]:
    """Write sync-only snapshot fields into the database (app stopped)."""
    conn = sqlite3.connect(db)
    try:
        cur = conn.cursor()
        s = SUPPRESSED
        cur.execute(
            "UPDATE repos SET suppressions = ? WHERE id = ? AND connection_id = ?",
            (
                json.dumps({s["check"]: "solo maintainer: no code owners"}),
                s["repo"],
                s["connection"],
            ),
        )
        suppressed = cur.rowcount
        p = CAPTURED_PRS
        prs = [
            {
                "title": "chore(deps): bump fastapi",
                "number": 41,
                "url": "https://github.rehearsal.invalid/get2knowio/hangar/pull/41",
                "kind": "dependabot",
                "created_at": "2026-12-01T10:00:00+00:00",
                "draft": False,
            },
            {
                "title": "feat: rehearsal fixture PR",
                "number": 42,
                "url": "https://github.rehearsal.invalid/get2knowio/hangar/pull/42",
                "kind": "human",
                "created_at": "2026-12-10T10:00:00+00:00",
                "draft": True,
            },
        ]
        cur.execute(
            "UPDATE repos SET pull_requests = ? WHERE id = ? AND connection_id = ?",
            (json.dumps(prs), p["repo"], p["connection"]),
        )
        captured = cur.rowcount
        # The live connection's cached snapshot of a repo whose NAME collides with a demo repo
        # (gh-main/hangar): two distinct rows keyed on (id, connection_id).
        cols = [r[1] for r in cur.execute("PRAGMA table_info(repos)")]
        row = cur.execute(
            f"SELECT {', '.join(cols)} FROM repos WHERE id = 'hangar' AND connection_id = 'gh-main'"
        ).fetchone()
        if row is None:
            raise SeedError("demo repo gh-main/hangar is missing; was the demo seed on?")
        values = dict(zip(cols, row, strict=True))
        values.update(
            connection_id=LIVE_ID,
            description="live connection's same-named repo",
            fails=json.dumps(["security_md"]),
            suppressions=json.dumps({"two_fa": "enforced at the IdP"}),
            pull_requests=None,
        )
        cur.execute(
            f"INSERT INTO repos ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
            list(values.values()),
        )
        conn.commit()
        if suppressed != 1 or captured != 1:
            raise SeedError(
                f"snapshot enrichment touched {suppressed}/{captured} rows, expected 1/1"
            )
        return {"suppressed": suppressed, "captured": captured, "collision_rows": 1}
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="seeding")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("enrich")
    p.add_argument("--db", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(enrich_snapshots(args.db)))
    except (SeedError, sqlite3.Error) as exc:
        print(f"seeding: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
