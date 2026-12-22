"""The upgrade rehearsal's starting releases and what each must see (spec 007).

``scripts/ops/rehearse.py`` needs Docker, so CI is the only place it runs end to end. What it
EXPECTS is pure and pinned here: which releases it starts from (``deploy/upgrade-starts.json``),
the environment each previous image gets, and the upgrade each start must get from an image —
the legacy reconcile from v0.3.11, an Alembic upgrade (or nothing, at the same head) from
v0.4.0 — including that no expectation for the v0.3.11 path is looser than before.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hangar.persistence.db import _script_directory
from tests.recovery_helpers import FIXTURE, FIXTURE_V0_4_0, REPO_ROOT, ops_module

rehearse = ops_module("rehearse")
seeding = rehearse.seeding
HEAD = _script_directory().get_current_head()
V0_3_11 = "ghcr.io/get2knowio/hangar@sha256:fd57a43e07e796d204d5b181ac712f8260f8ebbe464522b5a62708dc512c9c77"
V0_4_0 = "ghcr.io/get2knowio/hangar@sha256:ed89b5668749a6893bbd0f5cb6a56c7e12e04ad53ef8d51db3515f31d3f9e4c7"


def test_ci_rehearses_from_the_legacy_and_the_first_managed_release() -> None:
    starts = seeding.load_starts()
    assert list(starts) == ["v0.3.11", "v0.4.0"]
    legacy, managed = starts["v0.3.11"], starts["v0.4.0"]
    assert (legacy.image, legacy.revision, legacy.legacy) == (V0_3_11, None, True)
    assert (managed.image, managed.revision, managed.legacy) == (V0_4_0, "e7f1a3c5b9d2", False)
    assert REPO_ROOT / legacy.fixture == FIXTURE
    assert REPO_ROOT / managed.fixture == FIXTURE_V0_4_0


def _write(tmp_path: Path, starts: list[dict]) -> Path:
    path = tmp_path / "starts.json"
    path.write_text(json.dumps({"starts": starts}))
    return path


GOOD = {"release": "v9.9.9", "image": V0_4_0, "revision": "e7f1a3c5b9d2", "env": {}, "fixture": "x"}


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [{**GOOD, "image": "ghcr.io/get2knowio/hangar:0.4.0"}],  # a tag, not a digest pin
        [{**GOOD, "release": "0.4.0"}],
        [{**GOOD, "revision": "head"}],
        [GOOD, GOOD],
        [{**GOOD, "env": {"HANGAR_SECRET_KEY": "x"}}],
        [{**GOOD, "env": {"PATH": "/tmp"}}],
        [{**GOOD, "extra": 1}],
    ],
)
def test_the_starts_file_is_read_strictly(tmp_path: Path, bad: list[dict]) -> None:
    with pytest.raises(seeding.SeedError):
        seeding.load_starts(_write(tmp_path, bad))


def test_upgrade_from_v0_3_11_is_the_legacy_reconcile_with_a_pre_alembic_backup() -> None:
    plan = rehearse.expected_upgrade(None, HEAD)
    assert plan.migrates
    assert plan.signals == (
        "schema.migrate.backup",
        "schema.migrate.legacy_reconcile",
        "schema.migrate.complete",
    )
    assert plan.backup_prefix == "hangar-pre-migration-pre-alembic-"
    assert "schema.migrate.upgrade" in plan.absent and "schema.migrate.fresh" in plan.absent


def test_upgrade_from_an_older_managed_revision_is_an_alembic_upgrade() -> None:
    plan = rehearse.expected_upgrade("d4c1e8a7f3b6", "e7f1a3c5b9d2")
    assert plan.migrates
    assert plan.signals == (
        "schema.migrate.backup",
        "schema.migrate.upgrade",
        "schema.migrate.complete",
    )
    assert plan.backup_prefix == "hangar-pre-migration-d4c1e8a7f3b6-"
    assert "schema.migrate.legacy_reconcile" in plan.absent


def test_a_start_at_the_head_migrates_nothing_and_takes_no_backup() -> None:
    plan = rehearse.expected_upgrade("e7f1a3c5b9d2", "e7f1a3c5b9d2")
    assert not plan.migrates and plan.backup_prefix is None
    assert plan.signals == ("schema.migrate.current",)
    assert set(plan.absent) == set(rehearse.MIGRATION_SIGNALS)


def test_an_unknown_head_is_refused() -> None:
    with pytest.raises(rehearse.ScenarioFailed):
        rehearse.expected_upgrade(None, "")


def _driver(tmp_path: Path, release: str):  # noqa: ANN202
    start = seeding.load_starts()[release]
    return rehearse.Rehearsal("img", start.image, "linux/amd64", 0, tmp_path / "r", start)


def test_each_previous_image_gets_the_access_selector_it_reads(tmp_path: Path) -> None:
    legacy = _driver(tmp_path, "v0.3.11")
    # v0.3.11 reads only the legacy selector; the canonical one is harmless to it.
    assert legacy.previous_env()["HANGAR_FORWARD_AUTH"] == "disabled"
    assert legacy.previous_env()["HANGAR_ACCESS_MODE"] == "disabled"
    managed = _driver(tmp_path, "v0.4.0")
    assert "HANGAR_FORWARD_AUTH" not in managed.previous_env()
    assert managed.previous_env(HANGAR_SEED_DEMO_DATA="true")["HANGAR_SEED_DEMO_DATA"] == "true"
    for d in (legacy, managed):
        d.tmp.rmdir()


def _scenarios(names_results: list[tuple[str, str]]) -> list[dict]:
    return [{"name": n, "result": r} for n, r in names_results]


def test_not_applicable_is_recorded_never_a_pass(tmp_path: Path) -> None:
    driver = _driver(tmp_path, "v0.4.0")
    driver.head = "e7f1a3c5b9d2"
    driver.plan = rehearse.expected_upgrade(driver.start.revision, driver.head)
    assert driver.scenario("interrupted-migration-readonly", driver.interrupted_readonly)
    record = driver.scenarios[-1]
    assert record["result"] == "not-applicable"
    assert "no migration to fail" in record["details"]["not_applicable"]

    filler = [(f"s{i}", "pass") for i in range(13)]
    driver.scenarios = _scenarios([*filler, ("interrupted-migration-readonly", "not-applicable")])
    assert driver.verdict()
    # Any other not-applicable scenario, or one on a start that migrates, fails the run.
    driver.scenarios = _scenarios([*filler, ("upgrade-1", "not-applicable")])
    assert not driver.verdict()
    driver.plan = rehearse.expected_upgrade("d4c1e8a7f3b6", driver.head)
    driver.scenarios = _scenarios([*filler, ("interrupted-migration-readonly", "not-applicable")])
    assert not driver.verdict()
    driver.scenarios = _scenarios([*filler, ("x", "fail")])
    assert not driver.verdict()
    driver.scenarios = _scenarios(filler)  # too few scenarios ran
    assert not driver.verdict()
    driver.tmp.rmdir()


def test_the_report_names_its_start(tmp_path: Path) -> None:
    driver = _driver(tmp_path, "v0.4.0")
    driver.report.mkdir(parents=True)
    driver.key, driver.wrong_key = "k" * 44, "w" * 44
    driver.write_report("2026-12-22T00:00:00+00:00", True)
    doc = json.loads((driver.report / "rehearsal-report.json").read_text())
    assert doc["from"] == "v0.4.0" and doc["start_revision"] == "e7f1a3c5b9d2"
    assert doc["previous"] == V0_4_0
    md = (driver.report / "rehearsal-report.md").read_text()
    assert md.startswith("# Upgrade & recovery rehearsal from v0.4.0 — PASS")
    driver.tmp.rmdir()


@pytest.mark.parametrize("release", ["v0.3.11", "v0.4.0"])
def test_the_pre_upgrade_backup_is_compared_without_alembic_bookkeeping(
    tmp_path: Path, release: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The baseline leaves out ``alembic_version``; a managed start's backup manifest counts
    it. The first packaged run from v0.4.0 failed on exactly this, so pin it: the same data
    passes, and a lost row still fails."""
    driver = _driver(tmp_path, release)
    managed = driver.start.revision is not None
    counts = {"repos": 14, "audit_log": 4}
    driver.baseline = dict(counts)
    manifest = {
        "schema_revision": driver.start.revision,
        "counts": {**counts, **({"alembic_version": 1} if managed else {})},
        "bytes": 1,
        "sha256": "x",
    }
    backup = tmp_path / "b.db"
    Path(f"{backup}.json").write_text(json.dumps(manifest))
    for name, fn in {
        "run": lambda *a, **k: "c",
        "wait_healthy": lambda *a, **k: 0.0,
        "backup": lambda *a, **k: (backup, 0.1),
        "stop": lambda *a, **k: None,
        "previous_env": lambda *a, **k: {},
    }.items():
        monkeypatch.setattr(driver, name, fn)
    driver.prod = "vol"

    record: dict = {"details": {}}
    driver.backup_pre_upgrade(record)
    assert record["details"]["backup"] == backup.name

    manifest["counts"]["repos"] = 13
    Path(f"{backup}.json").write_text(json.dumps(manifest))
    with pytest.raises(Exception, match="backup counts"):
        driver.backup_pre_upgrade({"details": {}})
