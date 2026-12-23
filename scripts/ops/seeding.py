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

:func:`load_starts` reads ``deploy/upgrade-starts.json``, the releases an upgrade is rehearsed
from (v0.3.11, the last pre-Alembic release; v0.4.0, the first Alembic-managed one; and v0.5.0,
the first past spec 018's applicability migration).
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass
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


IMAGE_PIN = re.compile(r"^ghcr\.io/get2knowio/hangar@sha256:[0-9a-f]{64}$")
REVISION = re.compile(r"^[0-9a-f]{12}$")


@dataclass(frozen=True)
class Start:
    """A published release an upgrade is rehearsed from (``deploy/upgrade-starts.json``)."""

    release: str
    image: str  # the release's multi-platform index, pinned by digest
    revision: str | None  # the Alembic revision it stamps; None: pre-Alembic (legacy)
    env: dict[str, str]  # what it needs on top of HANGAR_ACCESS_MODE=disabled
    fixture: str  # the hermetic fixture generated from its source

    @property
    def legacy(self) -> bool:
        return self.revision is None


def starts_file() -> Path:
    # Resolved on call: this module is also piped into a container's ``python -``.
    return Path(__file__).resolve().parents[2] / "deploy" / "upgrade-starts.json"


def load_starts(path: Path | None = None) -> dict[str, Start]:
    """The rehearsed starting releases by release name, validated (refuses a malformed file)."""
    source = path or starts_file()
    doc = json.loads(source.read_text())
    entries = doc.get("starts")
    if not isinstance(entries, list) or not entries:
        raise SeedError(f"{source}: no starting release")
    starts: dict[str, Start] = {}
    for e in entries:
        if set(e) != {"release", "image", "revision", "env", "fixture"}:
            raise SeedError(f"{source}: unexpected keys in {e}")
        start = Start(e["release"], e["image"], e["revision"], dict(e["env"]), e["fixture"])
        if not re.fullmatch(r"v\d+\.\d+\.\d+", start.release):
            raise SeedError(f"{source}: release {start.release!r} is not vX.Y.Z")
        if start.release in starts:
            raise SeedError(f"{source}: {start.release} listed twice")
        if not IMAGE_PIN.fullmatch(start.image):
            raise SeedError(f"{source}: {start.release} image is not pinned by digest")
        if start.revision is not None and not REVISION.fullmatch(start.revision):
            raise SeedError(f"{source}: {start.release} revision {start.revision!r}")
        if any(not k.startswith("HANGAR_") or k == "HANGAR_SECRET_KEY" for k in start.env):
            raise SeedError(f"{source}: {start.release} env may only add non-secret HANGAR_*")
        starts[start.release] = start
    return starts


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
