"""Upgrade from the last release (v0.3.11) and restore, hermetically (spec 007 US1/US2/US4).

The starting point is ``fixtures/v0_3_11_seeded.sql``, a database written by the real v0.3.11
code. The packaged equivalent of every test here runs against the real images in CI
(``scripts/ops/rehearse.py``).
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hangar.persistence.db import _script_directory, apply_migrations, reset_engine
from tests.recovery_helpers import (
    DEMO_IDS,
    LIVE_ID,
    app_counts,
    backup_tool,
    load_fixture,
    ops_module,
    revision,
    table_counts,
    use_database,
)

HEAD = _script_directory().get_current_head()


def _fixture_counts(tmp_path: Path) -> dict[str, int]:
    return table_counts(load_fixture(tmp_path / "reference" / "hangar.db"))


def _client() -> TestClient:
    from hangar.main import create_app

    return TestClient(create_app())


def _stored(entries: list[dict]) -> list[dict]:
    return [{k: v for k, v in e.items() if k != "timestamp"} for e in entries]


def _check(detail: dict, check_id: str) -> dict:
    for group in detail["check_groups"]:
        for check in group["checks"]:
            if check["id"] == check_id:
                return check
    raise AssertionError(f"check {check_id} not in repo detail")


def test_fixture_is_a_pre_alembic_v0_3_11_database(tmp_path: Path) -> None:
    db = load_fixture(tmp_path / "hangar.db")
    assert revision(db) is None
    counts = table_counts(db)
    assert counts == {
        "audit_log": 4,
        "connections": 4,
        "github_app_registrations": 0,
        "policy": 1,
        "remediations": 1,
        "repos": 14,
    }


def test_upgrade_preserves_every_seeded_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = _fixture_counts(tmp_path)
    db = load_fixture(tmp_path / "data" / "hangar.db")
    use_database(monkeypatch, db)

    with _client() as client:
        # Schema: at the packaged head, with a pre-migration backup of the legacy database.
        assert revision(db) == HEAD
        backups = sorted((db.parent / "backups").glob("hangar-pre-migration-pre-alembic-*.db"))
        assert len(backups) == 1
        assert revision(backups[0]) is None and table_counts(backups[0]) == expected
        # Every legacy table keeps its rows; tables added since the release start empty —
        # except the announcements of the rule changes the upgrade crosses (spec 018, research
        # R9; catalog v3), written because this install has a policy.
        upgraded = app_counts(db)
        assert {t: upgraded[t] for t in expected} == expected
        assert {t: n for t, n in upgraded.items() if t not in expected and n} == {
            "score_set_events": 2
        }
        events = client.get("/api/v1/policy/history").json()["events"]
        assert len(events) == 2
        for announced in events:
            assert announced["actor"] == "hangar upgrade" and announced["scope"] == "install"
            assert announced["added"] == [] and announced["removed"] == []
        assert sorted(e["annotation"].split(":", 1)[0] for e in events) == [
            "Applicability rules introduced",
            "Catalog v3",
        ]

        # Snapshots taken before repository facts existed are not scored on a guess: they wait
        # for the next sync (spec 018), with no override. A live repo's facts await that sync; a
        # demo fixture is never synced, so startup records the fixture's own facts (review
        # finding 4) — these legacy demo rows still wait, on the pre-#204 ``evaluated``.
        for row in client.get("/api/v1/fleet/scorecard").json()["rows"]:
            assert row["score"]["score_pct"] is None
            assert row["score"]["unmeasured_reason"] in {
                "awaiting_evaluation",
                "all_suppressed",
                "nothing_determined",
            }, (
                row["connection_id"],
                row["repo_id"],
                row["score"],
            )
            if row["connection_id"] == LIVE_ID:
                assert row["score"]["not_applicable"] == 0

        # Connections: credential-less seeded rows are demo, the credentialed one is live,
        # and its stored credential decrypts with the key it was written under.
        posture = client.get("/api/v1/access").json()
        assert posture["credentials"] == {
            "ok": 1,
            "missing": 0,
            "unreadable": 0,
            "rejected": 0,
            "demo": 3,
        }
        cards = {c["id"]: c for c in client.get("/api/v1/providers").json()["connections"]}
        assert set(cards) == {*DEMO_IDS, LIVE_ID}

        # Selections survived (the live connection's allowlist and the demo selection).
        conn = sqlite3.connect(db)
        allow = dict(conn.execute("SELECT id, repo_allowlist FROM connections").fetchall())
        demo = dict(conn.execute("SELECT id, is_demo FROM connections").fetchall())
        conn.close()
        assert allow[LIVE_ID] == '["hangar", "api"]'
        assert allow["gh-labs"] == '["scorecard-exp", "webhook-lab"]'
        assert demo == {"gh-main": 1, "gh-labs": 1, "gitea": 1, LIVE_ID: 0}

        # Cached findings + suppression, captured PRs, the pending Hangar PR.
        dotfiles = client.get("/api/v1/repos/gh-main/dotfiles").json()
        assert _check(dotfiles, "codeowners")["status"] == "suppressed"
        assert _check(dotfiles, "license")["status"] == "fail"
        hangar = client.get("/api/v1/repos/gh-main/hangar").json()
        assert [p["url"].rsplit("/", 1)[1] for p in hangar["pull_requests"]] == ["41", "42"]
        pending = _check(hangar, "license")
        assert pending["status"] == "pending" and pending["open_pr_number"] == 143

        # The demo fixture's facts were backfilled at startup; no override was created.
        assert hangar["score"]["unmeasured_reason"] == "awaiting_evaluation"
        assert {t["evidence"] for t in hangar["traits"]} == {
            "Demo fixture (simulated; no provider was read)"
        }
        assert all(
            c["applicability"]["override"] is None
            for g in hangar["check_groups"]
            for c in g["checks"]
        )
        # The same repo NAME under the live connection is its own row with its own state: its
        # facts were never read, so they await the next sync — never taken from a fixture.
        twin = client.get(f"/api/v1/repos/{LIVE_ID}/hangar").json()
        assert twin["score"]["unmeasured_reason"] == "awaiting_evaluation"
        assert {t["value"] for t in twin["traits"]} == {None}
        assert {t["evidence"] for t in twin["traits"]} == {
            "Awaiting re-evaluation on the next sync"
        }
        assert _check(twin, "two_fa")["status"] == "suppressed"
        assert _check(twin, "license")["status"] != "pending"

        # Policy change and audit history.
        entries = {e["check_id"]: e for e in client.get("/api/v1/policy").json()["entries"]}
        assert entries["conventional"]["enabled"] is False
        audit = client.get("/api/v1/providers/audit").json()
        assert len(audit) == expected["audit_log"]
        assert any(e["result"] == "PR #143 opened" for e in audit)


def test_upgrade_twice_from_the_same_backup_is_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dumps = []
    for run in ("first", "second"):
        db = load_fixture(tmp_path / run / "hangar.db")
        use_database(monkeypatch, db)
        with _client():
            pass
        conn = sqlite3.connect(db)
        dumps.append("\n".join(conn.iterdump()))
        conn.close()
        assert revision(db) == HEAD
    assert dumps[0] == dumps[1]


class _IterationOrder(set):
    """A table's index set that iterates in a chosen order — standing in for a set of objects
    hashed by identity, whose order differs from one process to the next."""

    def __init__(self, items: set, *, reverse: bool) -> None:
        super().__init__(items)
        self._order = sorted(items, key=lambda i: str(i.name), reverse=reverse)

    def __iter__(self):  # type: ignore[no-untyped-def]
        return iter(self._order)


def test_upgrade_schema_does_not_depend_on_index_set_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rehearsal's two upgrades run in two processes, where ``Table.indexes`` (a set
    hashed by identity) iterates in different orders. SQLite keeps schema objects in creation
    order, so creating a table's indexes in set order made the same backup upgrade to two
    different dumps. Each run here sees the opposite order; the dumps must still match."""
    from hangar.persistence.db import Base

    multi = [t for t in Base.metadata.sorted_tables if len(t.indexes) > 1]
    assert multi, "no table has more than one index; this test would prove nothing"
    dumps = []
    for run, reverse in (("first", False), ("second", True)):
        for table in multi:
            monkeypatch.setattr(
                table, "indexes", _IterationOrder(set(table.indexes), reverse=reverse)
            )
        db = load_fixture(tmp_path / run / "hangar.db")
        use_database(monkeypatch, db)
        with _client():
            pass
        conn = sqlite3.connect(db)
        dumps.append("\n".join(conn.iterdump()))
        conn.close()
    assert dumps[0] == dumps[1]


async def test_restart_after_upgrade_migrates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = load_fixture(tmp_path / "hangar.db")
    use_database(monkeypatch, db)
    await apply_migrations()
    digest = hashlib.sha256(db.read_bytes()).hexdigest()
    backups = list((db.parent / "backups").iterdir())

    await reset_engine()
    await apply_migrations()  # the restart

    assert hashlib.sha256(db.read_bytes()).hexdigest() == digest
    assert list((db.parent / "backups").iterdir()) == backups


def test_backup_restore_into_a_clean_instance_keeps_state_and_audit_continuity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = backup_tool()
    source = load_fixture(tmp_path / "source" / "hangar.db")
    use_database(monkeypatch, source)
    with _client():
        pass  # upgrade the source
    manifest = tool.create(source, tmp_path / "backups" / "hangar-1.db")
    assert manifest["schema_revision"] == HEAD

    clean = tmp_path / "clean" / "hangar.db"
    restored = tool.restore(tmp_path / "backups" / "hangar-1.db", clean, replace=False)
    assert restored["counts"] == manifest["counts"]

    use_database(monkeypatch, clean)
    with _client() as client:
        assert table_counts(clean) == manifest["counts"]
        assert client.get("/api/v1/access").json()["credentials"]["unreadable"] == 0
        before = client.get("/api/v1/providers/audit?limit=500").json()

        r = client.post(
            "/api/v1/repos/gh-main/dotfiles/checks/license/remediate", json={"kind": "config_pr"}
        )
        assert r.status_code == 200, r.text
        after = client.get("/api/v1/providers/audit?limit=500").json()

    # Continuity: exactly one new entry, on top; every restored entry is unchanged.
    # (``timestamp`` is rendered relative to now, e.g. "3 hours ago", so it can roll over
    # between the two reads; every stored field is compared.)
    assert len(after) == len(before) + 1
    assert _stored(after[1:]) == _stored(before)
    assert after[0]["repo_id"] == "dotfiles"
    conn = sqlite3.connect(clean)
    ids = [r[0] for r in conn.execute("SELECT id FROM audit_log ORDER BY id")]
    conn.close()
    assert ids == list(range(1, len(after) + 1))


def test_rollback_restores_the_pre_upgrade_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The startup's pre-migration backup is the v0.3.11 database, restorable as-is."""
    tool = backup_tool()
    expected = _fixture_counts(tmp_path)
    db = load_fixture(tmp_path / "data" / "hangar.db")
    use_database(monkeypatch, db)
    with _client():
        pass
    (pre,) = (db.parent / "backups").glob("hangar-pre-migration-*.db")

    target = tmp_path / "rollback" / "hangar.db"
    tool.restore(pre, target, replace=False)
    assert revision(target) is None  # what v0.3.11 expects: no Alembic stamp
    assert table_counts(target) == expected
    assert "is_demo" not in {
        r[1] for r in sqlite3.connect(target).execute("PRAGMA table_info(connections)")
    }


def _rehearsal_module():  # noqa: ANN202 - operator script loaded by path
    return ops_module("rehearse")


def test_the_ci_rehearsal_assertions_hold_on_the_upgraded_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The packaged rehearsal's API checks, run in-process against the same upgrade.

    ``scripts/ops/rehearse.py`` can only run where Docker is; this keeps its assertions (the
    endpoints, shapes and expected seeded state it reads) honest on every test run, and proves
    they FAIL when the state they guard is missing.
    """
    db = load_fixture(tmp_path / "data" / "hangar.db")
    expected = app_counts(db)
    use_database(monkeypatch, db)
    rehearse = _rehearsal_module()
    start = rehearse.seeding.load_starts()["v0.3.11"]
    driver = rehearse.Rehearsal("unused", "unused", "linux/amd64", 0, tmp_path / "report", start)
    driver.baseline = expected
    driver.pending_pr_number = 143

    with _client() as client:

        def http(method: str, path: str, body: object = None, headers: dict | None = None):
            r = client.request(method, path, json=body, headers=headers or {})
            return r.status_code, r.json()

        driver.http = http
        record: dict = {"details": {}}
        driver.verify_api_state(record)
        assert "audit" in record["details"]["api_checks"]

        # Perturb the guarded state: the same checks must now fail.
        driver.pending_pr_number = 999
        with pytest.raises(rehearse.ScenarioFailed, match="pending PR number"):
            driver.verify_api_state({"details": {}})
        driver.pending_pr_number = 143
        driver.baseline = {**expected, "audit_log": expected["audit_log"] + 1}
        with pytest.raises(rehearse.ScenarioFailed, match="audit entries"):
            driver.verify_api_state({"details": {}})
    driver.tmp.rmdir()
