"""Post-merge verification from the PR link and check ids alone (spec 010 US5, SC-005)."""

from __future__ import annotations

import json
import shutil

import pytest

from tests.e2e_agent_workflow.agent import ScriptedAgent
from tests.e2e_agent_workflow.fixture import WIDGET_BROKEN, fixture_hangar, mixed_world

FIXED = ["ci_workflow_green", "contributing", "templates"]


@pytest.fixture
def opened(monkeypatch, tmp_path):
    """The acceptance repo with the workflow's PR open (not merged)."""
    with fixture_hangar(monkeypatch, tmp_path) as (api, live, provider):
        w, remote, cid = mixed_world(monkeypatch, tmp_path, api, live, provider)
        checkout = w.clone(remote)
        result = ScriptedAgent(w, remote, checkout).run("pr")
        assert result.pr is not None, {k: v.err for k, v in result.results.items()}
        yield w, remote, checkout, result.pr, provider


def _verify(w, checkout, pr, checks=FIXED):
    args = ["verify", "--pr", pr["url"]]
    for c in checks:
        args += ["--check", c]
    return w.cli(checkout, *args)


def _fresh_checkout(w, remote, name):
    """A later session: a different checkout, no run state, no chat history."""
    shutil.rmtree(w.state, ignore_errors=True)
    return w.clone(remote, name)


def test_verification_before_merge_is_refused_without_a_read(opened) -> None:
    w, remote, checkout, pr, provider = opened
    reads = len(provider.reads)
    res = _verify(w, checkout, pr)
    assert res.code == 4 and "refused[awaiting-review]" in res.err, res
    assert len(provider.reads) == reads  # Hangar was not asked to read anything


def test_merged_fixes_are_provider_verified_and_a_rerun_opens_nothing(opened) -> None:
    w, remote, checkout, pr, provider = opened
    merged = w.forge.merge(remote, pr["number"], w.tmp / "scratch")
    later = _fresh_checkout(w, remote, "later")

    res = _verify(w, later, pr)
    assert res.code == 0, (res.out, res.err)
    data = json.loads(next(w.state.rglob("verify.json")).read_text())
    assert data["merged_revision"] == merged
    assert data["revision_status"] == "confirmed"
    assert {r["check_id"]: r["status"] for r in data["rows"]} == dict.fromkeys(
        FIXED, "provider_verified"
    )
    assert data["persistent_failures"] == [] and data["new_failures"] == []
    assert data["baseline_known"] is True
    assert "branch_protection" in data["remaining_failures"]
    assert "hangar_verify_fix" in data["tool_calls"]

    # Rerun after the merge: stale evidence is refreshed, nothing safe is left, no new PR.
    agent = ScriptedAgent(w, remote, later)
    again = agent.run("pr")
    assert again.start.code == 0, again.start.err
    state = w.run_state(later)
    assert state["evidence"] in {"current", "refreshed"}
    assert state["observed_revision"] == merged
    assert again.stopped_at == "prepare"
    assert "refused[no-safe-change]" in again.results["prepare"].err
    assert len(w.forge.prs()) == 1


def test_a_merged_change_that_still_fails_is_reported(opened) -> None:
    w, remote, checkout, pr, provider = opened
    w.forge.merge(remote, pr["number"], w.tmp / "scratch")
    # After the merge a maintainer breaks the tests and removes the README.
    w.forge.maintainer_commit(
        remote, w.tmp / "scratch", {"widget.py": WIDGET_BROKEN, "README.md": None}
    )
    later = _fresh_checkout(w, remote, "later")

    res = _verify(w, later, pr)
    assert res.code == 1, (res.out, res.err)
    data = json.loads(next(w.state.rglob("verify.json")).read_text())
    status = {r["check_id"]: r["status"] for r in data["rows"]}
    assert status["ci_workflow_green"] == "still_failing"
    assert status["contributing"] == status["templates"] == "provider_verified"
    assert data["persistent_failures"] == ["ci_workflow_green"]
    assert data["new_failures"] == ["readme"]
    assert "Persistent failures: ci_workflow_green" in res.out
