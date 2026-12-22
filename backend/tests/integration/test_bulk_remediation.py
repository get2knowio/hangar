"""Spec 011 bulk remediation over the HTTP API, on the demo fleet (simulated, labelled).

The mixed live batch is ``test_bulk_mixed_batch``; execution semantics (bounds, quota,
cancel, restart, retry) are ``test_bulk_execution``. These cover the API contract.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from hangar.config import get_settings

GH_MAIN_LICENSE_FAILS = {"hangar", "conventional-bot", "dotfiles", "traefik-conf"}


@pytest.fixture(autouse=True)
def _bulk_writes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bulk writes are off by default for the beta; these tests exercise them, so opt in."""
    monkeypatch.setattr(get_settings(), "bulk_writes", True)


def _plan(client: TestClient, check: str = "license", **body: object) -> dict:
    r = client.post(f"/api/v1/checks/{check}/bulk-plans", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _wait(client: TestClient, run_id: str) -> dict:
    deadline = time.monotonic() + 20
    run: dict = {}
    while time.monotonic() < deadline:
        run = client.get(f"/api/v1/bulk-runs/{run_id}").json()
        if run["status"] not in ("running", "cancelling"):
            return run
        time.sleep(0.05)
    raise AssertionError(run)


def _audit_count(client: TestClient) -> int:
    return len(client.get("/api/v1/providers/audit?limit=500").json())


def test_plan_lists_every_target_with_its_change_or_its_reason(client: TestClient) -> None:
    audits = _audit_count(client)
    plan = _plan(client, connection_ids=["gh-main", "gitea"])
    assert plan["status"] == "planned" and plan["check_label"]
    by = {(t["connection_id"], t["repo_id"]): t for t in plan["targets"]}
    included = {r for (c, r), t in by.items() if c == "gh-main" and t["disposition"] == "included"}
    assert included == GH_MAIN_LICENSE_FAILS
    for repo in GH_MAIN_LICENSE_FAILS:
        t = by[("gh-main", repo)]
        assert t["state"] == "pending" and t["plan"]["simulated"] is True
        assert t["plan"]["path"] and t["plan_digest"].startswith("sha256:")
    # A passing repo is listed, with why it is not a target.
    assert by[("gh-main", "hola")]["exclusion_reason"] == "not_failing"
    assert by[("gh-main", "hola")]["detail"].startswith("current finding: ")
    # The read-only connection: excluded with the deep link, not an audited "action".
    for repo in ("backup-scripts", "lan-dns"):
        assert by[("gitea", repo)]["exclusion_reason"] == "read_only"
        assert by[("gitea", repo)]["deep_link_url"]
    # Repos of connections outside the filter are not in the plan at all.
    assert not any(c == "gh-labs" for c, _ in by)
    assert plan["summary"]["pending"] == 4 and plan["included"] == 4
    assert plan["total"] == len(plan["targets"])
    assert plan["can_confirm"] is True and plan["expires_at"]
    assert _audit_count(client) == audits  # planning records nothing


def test_confirm_executes_the_plan_and_a_second_plan_finds_nothing_to_do(
    client: TestClient,
) -> None:
    audits = _audit_count(client)
    plan = _plan(client, connection_ids=["gh-main"])
    r = client.post(f"/api/v1/bulk-runs/{plan['id']}/confirm")
    assert r.status_code == 202, r.text
    assert r.json()["confirmed_by"] == "local-operator"
    run = _wait(client, plan["id"])
    assert run["status"] == "completed"
    assert run["summary"]["succeeded"] == 4 and run["outcomes"] == {"simulated": 4}
    for t in run["targets"]:
        if t["disposition"] == "included":
            assert t["pr_url"] and t["audit_id"] and t["actor"] == "local-operator"
    assert _audit_count(client) == audits + 4  # one audited correction per target

    # The fixes are in flight now: a new plan excludes them, so there is nothing to confirm.
    again = _plan(client, connection_ids=["gh-main"])
    reasons = {t["repo_id"]: t["exclusion_reason"] for t in again["targets"]}
    assert {reasons[r] for r in GH_MAIN_LICENSE_FAILS} == {"in_flight"}
    assert again["can_confirm"] is False
    r = client.post(f"/api/v1/bulk-runs/{again['id']}/confirm")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "nothing_to_do"
    assert _audit_count(client) == audits + 4


def test_an_explicit_subset_is_all_that_is_planned(client: TestClient) -> None:
    plan = _plan(
        client,
        targets=[
            {"connection_id": "gh-main", "repo_id": "hangar"},
            {"connection_id": "gh-main", "repo_id": "hangar"},
            {"connection_id": "gh-main", "repo_id": "nope"},
        ],
    )
    by = {t["repo_id"]: t for t in plan["targets"]}
    assert set(by) == {"hangar", "nope"}
    assert by["hangar"]["disposition"] == "included"
    assert by["nope"]["exclusion_reason"] == "not_found"


def test_runs_are_listed_newest_first_with_counts_from_history(client: TestClient) -> None:
    first = _plan(client, connection_ids=["gh-main"])
    second = _plan(client, "security_md", connection_ids=["gh-labs"])
    body = client.get("/api/v1/bulk-runs").json()
    assert body["bulk_writes_enabled"] is True
    ids = [r["id"] for r in body["runs"]]
    assert ids.index(second["id"]) < ids.index(first["id"])
    listed = next(r for r in body["runs"] if r["id"] == first["id"])
    assert listed["summary"] == first["summary"] and "targets" not in listed


def test_cancel_a_planned_run(client: TestClient) -> None:
    plan = _plan(client, connection_ids=["gh-main"])
    r = client.post(f"/api/v1/bulk-runs/{plan['id']}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert r.json()["summary"]["cancelled"] == 4 and r.json()["summary"]["pending"] == 0
    r = client.post(f"/api/v1/bulk-runs/{plan['id']}/retry")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "nothing_to_do"
    r = client.post(f"/api/v1/bulk-runs/{plan['id']}/resume")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "invalid_state"


def test_a_report_or_link_check_is_not_bulk_eligible(client: TestClient) -> None:
    r = client.post("/api/v1/checks/two_fa/bulk-plans", json={})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "not_bulk_eligible"


def test_unknown_check_and_run_are_404(client: TestClient) -> None:
    assert client.post("/api/v1/checks/not-a-check/bulk-plans", json={}).status_code == 404
    assert client.get("/api/v1/bulk-runs/nope").status_code == 404
    assert client.post("/api/v1/bulk-runs/nope/confirm").status_code == 404


def test_the_unplanned_batch_endpoint_is_gone(client: TestClient) -> None:
    r = client.post(
        "/api/v1/checks/license/remediate-batch",
        json={"targets": [{"connection_id": "gh-main", "repo_id": "hangar"}]},
    )
    assert r.status_code in (404, 405)


def test_bulk_writes_can_be_disabled_for_the_beta(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "bulk_writes", False)
    plan = _plan(client, connection_ids=["gh-main"])  # planning still previews
    assert plan["can_confirm"] is False and plan["bulk_writes_enabled"] is False
    assert client.get("/api/v1/bulk-runs").json()["bulk_writes_enabled"] is False
    r = client.post(f"/api/v1/bulk-runs/{plan['id']}/confirm")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "bulk_writes_disabled"
    # Single-repo remediation is unaffected.
    r = client.post(
        "/api/v1/repos/gh-main/hangar/checks/license/remediate", json={"kind": "config_pr"}
    )
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("op", ["confirm", "resume", "retry", "cancel"])
def test_a_cancelled_run_answers_every_operation_with_a_code(client: TestClient, op: str) -> None:
    plan = _plan(client, connection_ids=["gh-main"])
    client.post(f"/api/v1/bulk-runs/{plan['id']}/cancel")
    r = client.post(f"/api/v1/bulk-runs/{plan['id']}/{op}")
    assert r.status_code == 409
    assert r.json()["detail"]["code"] in {"invalid_state", "nothing_to_do"}


def test_bulk_writes_are_off_by_default_for_the_beta() -> None:
    """Until a real-provider mixed batch is recorded (#235), an instance plans bulk runs but
    does not write them unless the operator opts in with HANGAR_BULK_WRITES=true."""
    from hangar.config import Settings

    assert Settings.model_fields["bulk_writes"].default is False


def test_a_target_outside_the_requested_scope_refuses_the_plan(client: TestClient) -> None:
    """Fail closed: an explicit target on a connection outside ``connection_ids`` is a caller
    error, never dropped quietly (the operator would review a set they did not ask for)."""
    r = client.post(
        "/api/v1/checks/license/bulk-plans",
        json={
            "connection_ids": ["gh-main"],
            "targets": [
                {"connection_id": "gh-main", "repo_id": "hangar"},
                {"connection_id": "gh-labs", "repo_id": "scorecard-exp"},
            ],
        },
    )
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "target_out_of_scope"
    assert "gh-labs" in r.json()["detail"]["message"]
    assert client.get("/api/v1/bulk-runs").json()["runs"] == []  # nothing was planned


# ------------------------------------------------------------------ spec 018: applicability
def _not_applicable(client: TestClient, repo: str, check: str = "license") -> None:
    r = client.post(
        "/api/v1/applicability/overrides",
        json={
            "check_id": check,
            "decision": "not_applicable",
            "reason": "Vendored mirror; the upstream licence applies",
            "repos": [{"connection_id": "gh-main", "repo_id": repo}],
        },
    )
    assert r.status_code == 200, r.text


def test_a_check_that_does_not_apply_is_excluded_from_the_plan(client: TestClient) -> None:
    _not_applicable(client, "hangar")
    plan = _plan(client, connection_ids=["gh-main"])
    by = {(t["connection_id"], t["repo_id"]): t for t in plan["targets"]}
    hangar = by[("gh-main", "hangar")]
    assert hangar["disposition"] == "excluded"
    assert hangar["exclusion_reason"] == "not_applicable"
    assert hangar["plan"] is None
    included = {r for (c, r), t in by.items() if t["disposition"] == "included"}
    assert included == GH_MAIN_LICENSE_FAILS - {"hangar"}


def test_a_target_that_stops_applying_before_execution_is_skipped(client: TestClient) -> None:
    audits = _audit_count(client)
    plan = _plan(client, connection_ids=["gh-main"])
    assert {t["repo_id"] for t in plan["targets"] if t["disposition"] == "included"} == (
        GH_MAIN_LICENSE_FAILS
    )
    _not_applicable(client, "dotfiles")  # between plan and confirm
    r = client.post(f"/api/v1/bulk-runs/{plan['id']}/confirm")
    assert r.status_code == 202, r.text
    run = _wait(client, plan["id"])
    by = {t["repo_id"]: t for t in run["targets"] if t["connection_id"] == "gh-main"}
    assert (by["dotfiles"]["state"], by["dotfiles"]["outcome"]) == ("skipped", "not_applicable")
    assert by["hangar"]["state"] == "succeeded"
    # No write (and so no audit entry) for the target that stopped applying.
    entries = client.get("/api/v1/providers/audit?limit=500").json()
    assert not [e for e in entries[: _audit_count(client) - audits] if e["repo_id"] == "dotfiles"]
