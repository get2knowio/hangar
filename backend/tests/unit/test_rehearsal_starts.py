"""The upgrade rehearsal's starting releases and what each must see (spec 007).

``scripts/ops/rehearse.py`` needs Docker, so CI is the only place it runs end to end. What it
EXPECTS is pure and pinned here: which releases it starts from (``deploy/upgrade-starts.json``),
the environment each previous image gets, and the upgrade each start must get from an image —
the legacy reconcile from v0.3.11, an Alembic upgrade (or nothing, at the same head) from
v0.4.0 and v0.5.0 — including that no expectation for the v0.3.11 path is looser than before,
and that only a start before spec 018's migration expects its announcement row.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hangar.persistence.db import _script_directory
from tests.recovery_helpers import FIXTURE, FIXTURE_V0_4_0, FIXTURE_V0_5_0, REPO_ROOT, ops_module

rehearse = ops_module("rehearse")
seeding = rehearse.seeding
HEAD = _script_directory().get_current_head()
V0_3_11 = "ghcr.io/get2knowio/hangar@sha256:fd57a43e07e796d204d5b181ac712f8260f8ebbe464522b5a62708dc512c9c77"
V0_4_0 = "ghcr.io/get2knowio/hangar@sha256:ed89b5668749a6893bbd0f5cb6a56c7e12e04ad53ef8d51db3515f31d3f9e4c7"
V0_5_0 = "ghcr.io/get2knowio/hangar@sha256:fa44c1f653421dfbd3b012ad270832b790c1c73b343fb210928f0a93d9902e22"


def test_ci_rehearses_from_the_legacy_and_both_managed_releases() -> None:
    starts = seeding.load_starts()
    assert list(starts) == ["v0.3.11", "v0.4.0", "v0.5.0"]
    legacy, managed, latest = starts["v0.3.11"], starts["v0.4.0"], starts["v0.5.0"]
    assert (legacy.image, legacy.revision, legacy.legacy) == (V0_3_11, None, True)
    assert (managed.image, managed.revision, managed.legacy) == (V0_4_0, "e7f1a3c5b9d2", False)
    assert (latest.image, latest.revision, latest.legacy) == (V0_5_0, "f3b8d2a6c4e1", False)
    assert latest.env == managed.env == {}
    assert REPO_ROOT / legacy.fixture == FIXTURE
    assert REPO_ROOT / managed.fixture == FIXTURE_V0_4_0
    assert REPO_ROOT / latest.fixture == FIXTURE_V0_5_0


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


def test_the_pre_announcement_revisions_are_exactly_the_ancestors_of_the_announcing_one() -> None:
    """Spec 018's migration adds one score-history row on an install with a policy; the
    rehearsal must know which starts cross it, so its list is pinned to the migration graph."""
    script = _script_directory()
    ancestors = {
        r.revision
        for r in script.iterate_revisions(rehearse.ANNOUNCING_REVISION, "base")
        if r.revision != rehearse.ANNOUNCING_REVISION
    }
    assert ancestors == set(rehearse.PRE_ANNOUNCEMENT_REVISIONS)


def test_the_pre_public_only_revisions_are_exactly_the_ancestors_of_catalog_v3() -> None:
    """Catalog v3's migration announces itself the same way; its list is pinned to the graph."""
    script = _script_directory()
    ancestors = {
        r.revision
        for r in script.iterate_revisions(rehearse.PUBLIC_ONLY_ANNOUNCING_REVISION, "base")
        if r.revision != rehearse.PUBLIC_ONLY_ANNOUNCING_REVISION
    }
    assert ancestors == set(rehearse.PRE_PUBLIC_ONLY_REVISIONS)
    assert [rev for rev, _ in rehearse.ANNOUNCEMENTS] == [
        rehearse.ANNOUNCING_REVISION,
        rehearse.PUBLIC_ONLY_ANNOUNCING_REVISION,
    ]


def test_an_upgrade_expects_one_announcement_row_per_announcing_migration_crossed() -> None:
    # Before spec 018: both spec 018's and catalog v3's rows.
    for start in (None, "e7f1a3c5b9d2", "d4c1e8a7f3b6"):
        plan = rehearse.expected_upgrade(start, HEAD)
        assert plan.announces == (("score_set_events", 2),), start
    # At spec 018 (v0.5.0): catalog v3's row only.
    assert rehearse.expected_upgrade(rehearse.ANNOUNCING_REVISION, HEAD).announces == (
        ("score_set_events", 1),
    )
    assert rehearse.expected_upgrade(HEAD, HEAD).announces == ()
    # An image older than spec 018 adds nothing; one at spec 018 adds only spec 018's row.
    assert rehearse.expected_upgrade("d4c1e8a7f3b6", "e7f1a3c5b9d2").announces == ()
    assert rehearse.expected_upgrade("d4c1e8a7f3b6", rehearse.ANNOUNCING_REVISION).announces == (
        ("score_set_events", 1),
    )


def test_each_start_expects_the_announcements_it_crosses() -> None:
    """v0.4.0 is before both announcing migrations, so its upgrade adds two rows; v0.5.0 stamps
    spec 018's, so it adds only catalog v3's — at this head and at any later one."""
    starts = seeding.load_starts()
    future = "ffffffffffff"
    for head in (HEAD, future):
        v040 = rehearse.expected_upgrade(starts["v0.4.0"].revision, head)
        assert v040.announces == (("score_set_events", 2),), head
        v050 = rehearse.expected_upgrade(starts["v0.5.0"].revision, head)
        assert v050.announces == (("score_set_events", 1),), head
    assert rehearse.expected_upgrade(starts["v0.5.0"].revision, future).migrates


def _counting_driver(tmp_path: Path, baseline: dict[str, int], start: str | None):  # noqa: ANN202
    driver = _driver(tmp_path, "v0.4.0")
    driver.baseline = dict(baseline)
    driver.head = HEAD
    driver.plan = rehearse.expected_upgrade(start, HEAD)
    return driver


def test_same_rows_allows_only_the_documented_announcement(tmp_path: Path) -> None:
    baseline = {"policy": 1, "repos": 3, "score_set_events": 0}
    driver = _counting_driver(tmp_path, baseline, "e7f1a3c5b9d2")
    counts = {"alembic_version": 1, "policy": 1, "repos": 3}
    # A pre-spec-018 start crosses both announcing migrations: exactly two rows.
    assert driver.same_rows({"counts": {**counts, "score_set_events": 2}})
    # An announcement missing, an extra one, or any other invented row is refused.
    assert not driver.same_rows({"counts": {**counts, "score_set_events": 1}})
    assert not driver.same_rows({"counts": {**counts, "score_set_events": 3}})
    assert not driver.same_rows({"counts": {**counts, "score_set_events": 2, "bulk_runs": 1}})
    # A v0.5.0 start crosses only catalog v3's.
    v050 = _counting_driver(tmp_path, baseline, rehearse.ANNOUNCING_REVISION)
    assert v050.same_rows({"counts": {**counts, "score_set_events": 1}})
    assert not v050.same_rows({"counts": {**counts, "score_set_events": 2}})
    # An install without a policy gets no announcement, so none is allowed.
    bare = _counting_driver(tmp_path, {"policy": 0, "repos": 0}, "e7f1a3c5b9d2")
    assert bare.same_rows({"counts": {"policy": 0, "repos": 0, "score_set_events": 0}})
    assert not bare.same_rows({"counts": {"policy": 0, "repos": 0, "score_set_events": 1}})
    # The legacy start has no score_set_events table in its baseline: it may hold only that row.
    legacy = _counting_driver(tmp_path, {"policy": 1, "repos": 3}, None)
    assert legacy.same_rows({"counts": {"policy": 1, "repos": 3, "score_set_events": 2}})
    # At the same head nothing may be added.
    same = _counting_driver(tmp_path, baseline, HEAD)
    assert same.same_rows({"counts": {**counts, "score_set_events": 0}})
    assert not same.same_rows({"counts": {**counts, "score_set_events": 1}})


@pytest.mark.parametrize("start", ["e7f1a3c5b9d2", None])
def test_a_database_left_at_its_starting_revision_holds_the_baseline_exactly(
    tmp_path: Path, start: str | None
) -> None:
    """A kill that lands before the migration leaves the starting revision and the baseline
    rows; the announcement belongs only to a migrated database. The first packaged run of the
    applicability migration failed interrupted-migration-killed on exactly this."""
    baseline = {"policy": 1, "repos": 3} | ({"score_set_events": 0} if start else {})
    driver = _counting_driver(tmp_path, baseline, start)
    unmigrated = {"schema_revision": start, "counts": dict(baseline)}
    assert driver.same_rows(unmigrated)
    assert not driver.same_rows(
        {"schema_revision": start, "counts": {**baseline, "score_set_events": 1}}
    )
    assert not driver.same_rows({"schema_revision": HEAD, "counts": dict(baseline)})
    assert driver.same_rows(
        {"schema_revision": HEAD, "counts": {**baseline, "score_set_events": 2}}
    )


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
    latest = _driver(tmp_path, "v0.5.0")
    assert "HANGAR_FORWARD_AUTH" not in latest.previous_env()
    assert latest.previous_env()["HANGAR_ACCESS_MODE"] == "disabled"
    for d in (legacy, managed, latest):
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


def test_the_v0_5_0_start_at_this_head_has_no_migration_to_interrupt(tmp_path: Path) -> None:
    """Today's head is v0.5.0's, so its rehearsal records the read-only interrupted migration
    not-applicable (the v0.3.11 and v0.4.0 starts migrate, and gate it)."""
    driver = _driver(tmp_path, "v0.5.0")
    driver.head = HEAD
    driver.plan = rehearse.expected_upgrade(driver.start.revision, driver.head)
    if HEAD != driver.start.revision:
        assert driver.plan.migrates  # the head has moved: the scenario now gates from v0.5.0
    else:
        assert driver.scenario("interrupted-migration-readonly", driver.interrupted_readonly)
        assert driver.scenarios[-1]["result"] == "not-applicable"
        assert not rehearse.expected_upgrade(driver.start.revision, HEAD).migrates
    for release in ("v0.3.11", "v0.4.0"):
        start = seeding.load_starts()[release]
        assert rehearse.expected_upgrade(start.revision, HEAD).migrates, release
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


@pytest.mark.parametrize("release", ["v0.3.11", "v0.4.0", "v0.5.0"])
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
