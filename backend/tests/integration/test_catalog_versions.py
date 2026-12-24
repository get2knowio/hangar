"""Issue #263: catalog versions, preview checks and acceptance at every scope.

Covers the acceptance criteria: a fresh and an upgraded install report the same scored set;
no upgrade changes a score until an operator accepts; a check in the catalog but absent from
the stored policy is preview (not silently enabled, not silently hidden); each acceptance
scope (install, policy, repo) works, shows its impact first, and is recorded in the score
history.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from hangar.domain.checks import CATALOG
from hangar.domain.models import CheckState, Repo
from hangar.domain.policy import default_policy, score_breakdown
from hangar.persistence import repositories as repo_store
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import PolicyRow, RepoRow
from hangar.services.sync import SyncService
from tests.applicability_helpers import ALL_FACTS

NEW = "readme_badges"
# Catalog v3's addition: in preview beside NEW on every install whose policy predates both.
PVR = "private_vulnerability_reporting"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _catalog(client: TestClient) -> dict:
    r = client.get("/api/v1/catalog")
    assert r.status_code == 200
    return r.json()


def _check(body: dict, check_id: str) -> dict:
    return next(c for g in body["groups"] for c in g["checks"] if c["id"] == check_id)


def _detail(client: TestClient, conn: str, repo: str) -> dict:
    r = client.get(f"/api/v1/repos/{conn}/{repo}")
    assert r.status_code == 200
    return r.json()


def _finding(detail: dict, check_id: str) -> dict | None:
    return next(
        (c for g in detail["check_groups"] for c in g["checks"] if c["id"] == check_id), None
    )


def _store_legacy_policy(entries: list[dict], catalog_version: int | None = None) -> None:
    """Replace the stored policy as an install created before versioning left it."""

    async def go() -> None:
        async with get_sessionmaker()() as s:
            row = await s.get(PolicyRow, "default")
            assert row is not None
            row.entries = entries
            row.catalog_version = catalog_version
            await s.commit()

    _run(go())


# ------------------------------------------------------------------ fresh installs
def test_a_fresh_install_scores_the_baseline_and_previews_later_checks(client) -> None:
    policy = client.get("/api/v1/policy").json()
    assert policy["catalog_version"] == 1
    assert NEW not in {e["check_id"] for e in policy["entries"]}

    body = _catalog(client)
    assert body["catalog_version"] == 3
    assert body["baseline_catalog_version"] == 1
    assert body["policy_catalog_version"] == 1
    assert body["preview_count"] == 2
    assert [c["id"] for c in body["new_checks"]] == [PVR, NEW]  # catalog (group) order
    pvr, new = body["new_checks"]
    assert (new["group"], new["tier"], new["introduced_in"]) == ("Project meta", "report", 2)
    assert (pvr["group"], pvr["tier"], pvr["introduced_in"]) == ("Security", "patch", 3)
    check = _check(body, NEW)
    assert (check["state"], check["enabled"], check["introduced_in"]) == ("preview", False, 2)
    assert _check(body, PVR)["state"] == "preview"
    assert body["enabled_count"] == len(CATALOG) - 2


def test_a_preview_check_is_shown_with_its_failures_but_never_scored(client) -> None:
    # dotfiles' seeded snapshot fails readme_badges.
    detail = _detail(client, "gh-main", "dotfiles")
    f = _finding(detail, NEW)
    assert f is not None
    assert (f["status"], f["scored"], f["policy_state"], f["accepted_scope"]) == (
        "fail",
        False,
        "preview",
        None,
    )
    score = detail["score"]
    # Two preview checks (NEW fails, PVR passes on the demo fixture).
    assert score["preview"] == 2 and score["preview_fail"] == 1
    assert score["repo_accepted"] == []
    # In neither the numerator nor the denominator.
    assert score["enabled"] == len(CATALOG) - 2
    scored_ids = {c["id"] for g in detail["check_groups"] for c in g["checks"] if c["scored"]}
    assert NEW not in scored_ids and len(scored_ids) == score["enabled"]
    # The scorecard keeps it out of the matrix but lists it with its failures.
    sc = client.get("/api/v1/fleet/scorecard").json()
    assert NEW not in {c["id"] for c in sc["checks"]}
    preview = {c["id"]: c for c in sc["preview_checks"]}
    assert preview[NEW]["fail_count"] >= 1
    # The catalog counts its failures too (honest state, not hidden).
    assert _check(_catalog(client), NEW)["fail_count"] >= 1


def test_fresh_and_upgraded_installs_report_the_same_scored_set(client) -> None:
    fresh = {e["check_id"] for e in client.get("/api/v1/policy").json()["entries"]}
    # An install created before versioning, with every then-existing check stored enabled.
    _store_legacy_policy(
        [{"check_id": c, "enabled": True, "params": {}, "severity": "medium"} for c in fresh]
    )
    upgraded = _catalog(client)
    assert upgraded["policy_catalog_version"] == 1  # NULL reads as version 1
    assert [c["id"] for c in upgraded["new_checks"]] == [PVR, NEW]
    assert {
        c["id"] for g in upgraded["groups"] for c in g["checks"] if c["state"] == "enabled"
    } == fresh


def test_a_check_absent_from_an_old_policy_is_preview_not_disabled(client) -> None:
    """dependency_graph (#110) on an install created before it shipped: it used to be
    silently hidden. Stored entries keep their state; the missing one is preview."""
    entries = [
        {"check_id": c, "enabled": c != "two_fa", "params": {}, "severity": "medium"}
        for c in CATALOG
        if c not in ("dependency_graph", NEW)
    ]
    _store_legacy_policy(entries)
    body = _catalog(client)
    assert _check(body, "dependency_graph")["state"] == "preview"
    assert _check(body, "two_fa")["state"] == "disabled"  # an explicit entry keeps its state
    assert [c["id"] for c in body["new_checks"]] == ["dependency_graph", NEW]
    detail = _detail(client, "gh-main", "hangar")
    dg = _finding(detail, "dependency_graph")
    assert dg is not None and dg["scored"] is False
    assert _finding(detail, "two_fa") is None  # disabled: not shown, not scored


def test_no_upgrade_changes_a_score_until_accepted(client, monkeypatch) -> None:
    """A check added in a later catalog version leaves every score as it was."""
    before = client.get("/api/v1/fleet/overview").json()
    from hangar.domain import checks as checks_mod
    from hangar.domain import policy as policy_mod
    from hangar.domain.models import Check, RemediationTier

    later = Check(
        id="future_rule",
        label="Future rule",
        group="Security",
        tier=RemediationTier.report,
        evidence_fail="x",
        introduced_in=4,
    )
    catalog = {**checks_mod.CATALOG, later.id: later}
    ordered = [*checks_mod.all_checks(), later]
    monkeypatch.setattr(checks_mod, "CATALOG", catalog)
    monkeypatch.setattr(policy_mod, "CATALOG", catalog)
    monkeypatch.setattr(policy_mod, "CATALOG_VERSION", 4)
    monkeypatch.setattr(policy_mod, "all_checks", lambda: ordered)
    after = client.get("/api/v1/fleet/overview").json()
    assert [r["hygiene_pct"] for r in after["repos"]] == [r["hygiene_pct"] for r in before["repos"]]
    assert after["summary"]["compliance_pct"] == before["summary"]["compliance_pct"]


# -------------------------------------------------------------------- install scope
def test_install_scope_previews_then_accepts_and_records_history(client) -> None:
    req = {"scope": "install", "check_ids": [NEW]}
    before_policy = client.get("/api/v1/policy").json()
    impact = client.post("/api/v1/policy/acceptance/preview", json=req)
    assert impact.status_code == 200, impact.text
    imp = impact.json()
    assert imp["scope"] == "install" and imp["policy_id"] is None
    assert [c["id"] for c in imp["checks"]] == [NEW]
    assert (imp["catalog_version_before"], imp["catalog_version_after"]) == (1, 2)
    assert imp["affected_count"] == imp["repo_count"] > 0
    dotfiles = next(r for r in imp["repos"] if r["repo_id"] == "dotfiles")
    assert dotfiles["added"] == [NEW]
    assert dotfiles["after"]["denominator"] == dotfiles["before"]["denominator"] + 1
    assert dotfiles["delta"] is not None and dotfiles["delta"] < 0  # it fails the check
    # The dry run changed nothing.
    assert client.get("/api/v1/policy").json() == before_policy
    assert client.get("/api/v1/policy/history").json()["events"] == []

    r = client.post("/api/v1/policy/acceptance", json=req)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["impact"] == imp
    assert out["policy"]["catalog_version"] == 2
    assert {"check_id": NEW, "enabled": True}.items() <= next(
        e for e in out["policy"]["entries"] if e["check_id"] == NEW
    ).items()
    (event,) = out["events"]
    assert event["annotation"] == "+1 check (readme_badges)"
    assert (event["scope"], event["added"], event["actor"]) == ("install", [NEW], "local-operator")
    assert (event["catalog_version_before"], event["catalog_version_after"]) == (1, 2)

    body = _catalog(client)
    # Version 2 is now fully reviewed; v3's check stays in preview until accepted on its own.
    assert body["preview_count"] == 1 and body["policy_catalog_version"] == 2
    detail = _detail(client, "gh-main", "dotfiles")
    assert _finding(detail, NEW)["scored"] is True
    assert detail["score"]["preview"] == 1
    assert detail["score"]["score_pct"] == dotfiles["after"]["score_pct"]
    assert detail["score_history"][0]["annotation"] == "+1 check (readme_badges)"
    assert client.get("/api/v1/policy/history").json()["events"][0]["id"] == event["id"]

    # Accepting again: nothing is in preview any more.
    again = client.post("/api/v1/policy/acceptance", json=req)
    assert again.status_code == 409


def test_policy_scope_names_its_policy(client) -> None:
    ok = client.post(
        "/api/v1/policy/acceptance/preview",
        json={"scope": "policy", "policy_id": "default", "check_ids": [NEW]},
    )
    assert ok.status_code == 200 and ok.json()["policy_id"] == "default"
    missing = client.post(
        "/api/v1/policy/acceptance",
        json={"scope": "policy", "policy_id": "team-x", "check_ids": [NEW]},
    )
    assert missing.status_code == 404
    applied = client.post("/api/v1/policy/acceptance", json={"scope": "policy", "check_ids": [NEW]})
    assert applied.status_code == 200
    assert applied.json()["events"][0]["scope"] == "policy"
    assert client.get("/api/v1/policy").json()["catalog_version"] == 2


def test_acceptance_refuses_bad_requests(client) -> None:
    post = client.post
    assert (
        post(
            "/api/v1/policy/acceptance/preview", json={"scope": "install", "check_ids": []}
        ).status_code
        == 422
    )
    assert (
        post(
            "/api/v1/policy/acceptance/preview", json={"scope": "install", "check_ids": ["nope"]}
        ).status_code
        == 404
    )
    # An enabled check is not in preview.
    assert (
        post(
            "/api/v1/policy/acceptance", json={"scope": "install", "check_ids": ["license"]}
        ).status_code
        == 409
    )
    assert (
        post("/api/v1/policy/acceptance", json={"scope": "repo", "check_ids": [NEW]}).status_code
        == 422
    )
    assert (
        post(
            "/api/v1/policy/acceptance",
            json={
                "scope": "repo",
                "check_ids": [NEW],
                "repos": [{"connection_id": "gh-main", "repo_id": "nope"}],
            },
        ).status_code
        == 404
    )
    assert client.get("/api/v1/policy/history").json()["events"] == []


# ----------------------------------------------------------------------- repo scope
def test_repo_scope_scores_the_check_for_that_repo_only(client) -> None:
    target = {"connection_id": "gh-main", "repo_id": "dotfiles"}
    req = {"scope": "repo", "check_ids": [NEW], "repos": [target]}
    imp = client.post("/api/v1/policy/acceptance/preview", json=req).json()
    assert imp["repo_count"] == 1 and imp["affected_count"] == 1
    (row,) = imp["repos"]
    assert (row["connection_id"], row["repo_id"], row["added"]) == ("gh-main", "dotfiles", [NEW])
    assert imp["catalog_version_after"] == imp["catalog_version_before"] == 1

    other_before = _detail(client, "gh-main", "hangar")["score"]
    out = client.post("/api/v1/policy/acceptance", json=req).json()
    (event,) = out["events"]
    assert (event["scope"], event["connection_id"], event["repo_id"]) == (
        "repo",
        "gh-main",
        "dotfiles",
    )
    assert event["annotation"] == "+1 check (readme_badges)"

    detail = _detail(client, "gh-main", "dotfiles")
    f = _finding(detail, NEW)
    assert (f["scored"], f["accepted_scope"], f["policy_state"]) == (True, "repo", "preview")
    # The breakdown names the check this repo scores beyond the install baseline.
    assert detail["score"]["repo_accepted"] == [NEW]
    assert detail["score"]["score_pct"] == row["after"]["score_pct"]
    assert detail["score"]["preview"] == 1  # PVR is still in preview
    assert detail["score_history"][0]["id"] == event["id"]
    # Every surface agrees on the per-repo score.
    sc_row = next(
        r
        for r in client.get("/api/v1/fleet/scorecard").json()["rows"]
        if r["repo_id"] == "dotfiles" and r["connection_id"] == "gh-main"
    )
    assert sc_row["score"] == detail["score"]
    ov_row = next(
        r for r in client.get("/api/v1/fleet/overview").json()["repos"] if r["id"] == "dotfiles"
    )
    assert ov_row["score"] == detail["score"]

    # Other repos are untouched and still see it in preview; the policy did not move.
    other = _detail(client, "gh-main", "hangar")
    assert other["score"] == other_before
    assert _finding(other, NEW)["scored"] is False
    assert other["score_history"] == []  # a repo-scope event is not another repo's history
    body = _catalog(client)
    assert body["policy_catalog_version"] == 1
    new_checks = {c["id"]: c for c in body["new_checks"]}
    assert new_checks[NEW]["repo_accepted_count"] == 1
    assert new_checks[PVR]["repo_accepted_count"] == 0

    # Accepting the same repo again is a no-op; withdrawing restores the preview.
    assert client.post("/api/v1/policy/acceptance", json=req).json()["events"] == []
    wreq = {"check_ids": [NEW], "repos": [target]}
    wimp = client.post("/api/v1/policy/acceptance/withdraw/preview", json=wreq).json()
    assert wimp["repos"][0]["removed"] == [NEW]
    w = client.post("/api/v1/policy/acceptance/withdraw", json=wreq).json()
    assert w["events"][0]["annotation"] == "-1 check (readme_badges)"
    back = _detail(client, "gh-main", "dotfiles")
    assert _finding(back, NEW)["scored"] is False and back["score"]["repo_accepted"] == []


def test_repo_scope_then_install_scope(client) -> None:
    """An install acceptance after a repo pilot moves every other repo; the piloted repo's
    score is unchanged by it (it already scored the check)."""
    target = {"connection_id": "gh-main", "repo_id": "dotfiles"}
    client.post(
        "/api/v1/policy/acceptance", json={"scope": "repo", "check_ids": [NEW], "repos": [target]}
    )
    imp = client.post(
        "/api/v1/policy/acceptance/preview", json={"scope": "install", "check_ids": [NEW]}
    ).json()
    assert ("gh-main", "dotfiles") not in {(r["connection_id"], r["repo_id"]) for r in imp["repos"]}
    assert imp["affected_count"] == imp["repo_count"] - 1


# ----------------------------------------------------------------------- toggles
def test_policy_toggles_are_annotated_but_target_changes_are_not(client) -> None:
    client.patch("/api/v1/policy", json={"check_id": "cooldown", "params": {"target": 9}})
    assert client.get("/api/v1/policy/history").json()["events"] == []
    client.patch("/api/v1/policy", json={"check_id": "two_fa", "enabled": False})
    (event,) = client.get("/api/v1/policy/history").json()["events"]
    assert (event["annotation"], event["removed"], event["scope"]) == (
        "-1 check (two_fa)",
        ["two_fa"],
        "policy",
    )
    # Enabling a preview check from the catalog toggle reviews it, so the version moves on.
    p = client.patch("/api/v1/policy", json={"check_id": NEW, "enabled": True}).json()
    assert p["catalog_version"] == 2
    events = client.get("/api/v1/policy/history").json()["events"]
    assert events[0]["annotation"] == "+1 check (readme_badges)"


# ------------------------------------------------------------- never automatic (II)
async def test_a_sync_never_accepts_or_drops_a_repo_acceptance(client) -> None:
    sm = get_sessionmaker()
    async with sm() as s:
        row = await s.get(RepoRow, ("dotfiles", "gh-main"))
        assert row is not None
        row.accepted_checks = {NEW: {"by": "op", "at": "2026-12-21T00:00:00+00:00"}}
        await s.commit()
        snapshot = row.to_domain().model_copy(update={"accepted_checks": [], "check_details": {}})
        await SyncService(sm)._upsert_repo(s, snapshot)
        await s.commit()
    async with sm() as s:
        repo = await repo_store.get_repo(s, "dotfiles", "gh-main")
    assert repo is not None and repo.accepted_checks == [NEW]


async def test_a_legacy_policy_row_reads_as_catalog_version_1(client) -> None:
    async with get_sessionmaker()() as s:
        row = await s.get(PolicyRow, "default")
        assert row is not None
        row.catalog_version = None
        await s.commit()
        policy = await repo_store.get_policy(s)
    assert policy.catalog_version == 1


@pytest.mark.parametrize("accepted", [[], [NEW]])
def test_domain_breakdown_counts_preview_apart(accepted) -> None:
    policy = default_policy()
    assert policy.state(NEW) is CheckState.preview
    repo = Repo(
        id="r",
        connection_id="c",
        evaluated=list(CATALOG),
        fails=[NEW],
        accepted_checks=accepted,
        traits=ALL_FACTS,
    )
    b = score_breakdown(repo, policy)
    if accepted:
        assert (b.enabled, b.fail, b.preview, b.repo_accepted) == (
            len(CATALOG) - 1,
            1,
            1,
            [NEW],
        )
    else:
        assert (b.enabled, b.fail, b.preview, b.preview_fail) == (len(CATALOG) - 2, 0, 2, 1)
        assert b.score_pct == 100  # a failing preview check never lowers the score
