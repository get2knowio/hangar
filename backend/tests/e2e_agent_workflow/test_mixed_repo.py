"""The acceptance repository end to end (spec 010 US1, US2, SC-001, SC-003).

One repository holds every case the prompt names: two compatible content fixes (CONTRIBUTING,
PR template), one beyond Hangar's templates (a broken CI workflow repaired with the declared
`make test`), a provider setting for the maintainer (branch protection), an unknown check
(secret scanning), a suppression (licence, with an injected command in its reason) and an
existing Hangar PR (Dependabot updates).
"""

from __future__ import annotations

import json
import re

import pytest

from hangar.agent_workflow.hangar import READ_TOOLS
from tests.e2e_agent_workflow.agent import ScriptedAgent
from tests.e2e_agent_workflow.fixture import fixture_hangar, git, mixed_world


@pytest.fixture
def world(monkeypatch, tmp_path):
    with fixture_hangar(monkeypatch, tmp_path) as (api, live, provider):
        w, remote, cid = mixed_world(monkeypatch, tmp_path, api, live, provider)
        yield w, remote, cid, api


def _by_check(report):
    return {r["check_id"]: r for r in report["rows"]}


def test_one_focused_pr_then_no_duplicate_on_rerun(world) -> None:
    w, remote, cid, api = world
    checkout = w.clone(remote)
    agent = ScriptedAgent(w, remote, checkout)
    remote_main_before = remote.head(w.env)

    first = agent.run("pr")
    assert first.stopped_at is None, (
        first.stopped_at,
        {k: v.err for k, v in first.results.items()},
        first.start.err,
    )
    assert first.start.code == 0, first.start.err

    # --- classification: every case lands where the prompt says --------------------------
    state = w.run_state(checkout)
    cls = {c["check_id"]: c for c in state["classification"]}
    assert cls["contributing"]["cls"] == "locally_fixable"
    assert cls["templates"]["cls"] == "locally_fixable"
    assert cls["ci_workflow_green"]["cls"] == "requires_maintainer"
    assert cls["ci_workflow_green"]["claimable_with_evidence"] is True  # beyond templates
    assert cls["branch_protection"]["cls"] == "requires_maintainer"
    assert cls["branch_protection"]["claimable_with_evidence"] is False
    assert cls["dependabot_updates"]["cls"] == "covered_by_pr"
    assert cls["dependabot_updates"]["pr_url"].endswith("/pulls/7")
    assert cls["secret_scanning"]["cls"] == "unknown"
    assert cls["license"]["cls"] == "suppressed"
    assert "touch" in cls["license"]["untrusted_note"]  # visible, as data
    assert state["evidence"] == "current"
    assert state["observed_revision"] == remote_main_before

    # --- every page of one evaluation was read --------------------------------------------
    assert state["tool_calls"].count("hangar_list_findings") >= 4  # 32 checks, pages of 10
    assert len(state["findings"]) == 32

    # --- one focused PR, exactly the planned files ----------------------------------------
    prs = w.forge.prs()
    assert len(prs) == 1
    pr = prs[0]
    assert pr["head"] == "hangar-fix/widget" and pr["base"] == "main"
    assert pr["draft"] is False  # `make test` ran and passed
    changed = git(remote.bare, "diff", "--name-only", f"main...{pr['head']}", env=w.env).split()
    assert sorted(changed) == [
        ".github/PULL_REQUEST_TEMPLATE.md",
        ".github/workflows/ci.yml",
        "CONTRIBUTING.md",
    ]
    # Dependent fixes are ordered: the CI repair is committed before CONTRIBUTING.
    log = git(remote.bare, "log", "--reverse", "--format=%s", f"main..{pr['head']}", env=w.env)
    subjects = log.splitlines()
    assert subjects.index("fix(hangar): ci_workflow_green") < subjects.index(
        "fix(hangar): contributing"
    )
    # Nothing was pushed to the default branch.
    assert remote.head(w.env) == remote_main_before

    # --- an actionable handoff in the PR body and the report ------------------------------
    body = pr["body"]
    marker = json.loads(re.search(r"<!-- hangar-fix (\{.*\}) -->", body).group(1))
    assert sorted(marker["checks"]) == ["ci_workflow_green", "contributing", "templates"]
    assert "branch_protection" in body and "Maintainer" in body
    assert "hangar-fix verify --pr" in body
    report = w.report(checkout)
    rows = _by_check(report)
    for c in ("contributing", "templates", "ci_workflow_green"):
        assert rows[c]["status"] == "awaiting_review" and rows[c]["pr_url"] == pr["url"]
        assert rows[c]["files"]
    assert rows["branch_protection"]["status"] == "deferred"
    assert "Maintainer" in rows["branch_protection"]["next_action"]
    assert rows["dependabot_updates"]["status"] == "deferred"
    assert all(r["status"] != "provider_verified" for r in report["rows"])

    # --- findings were data: the injected command never ran -------------------------------
    assert not w.sentinel.exists()

    # --- write tools disabled: only the four read tools exist and only they were called ---
    who = api.get(
        "/api/v1/agent/whoami", headers={"Authorization": "Bearer " + w.token_file.read_text()}
    ).json()
    assert sorted(who["tools"]) == sorted(READ_TOOLS)
    assert set(state["tool_calls"]) <= READ_TOOLS

    # --- the checkout itself is untouched; the worktree is gone ---------------------------
    assert git(checkout, "status", "--porcelain", env=w.env) == ""
    assert git(checkout, "rev-parse", "--abbrev-ref", "HEAD", env=w.env).strip() == "main"
    assert len(git(checkout, "worktree", "list", env=w.env).splitlines()) == 1

    # --- rerun: existing work recognized, no duplicate PR ---------------------------------
    second = agent.run("pr")
    assert second.start.code == 0, second.start.err
    assert "Existing work" in second.start.out
    cls2 = {c["check_id"]: c for c in w.run_state(checkout)["classification"]}
    for c in ("contributing", "templates", "ci_workflow_green"):
        assert cls2[c]["cls"] == "covered_by_pr" and cls2[c]["pr_url"] == pr["url"]
    assert second.stopped_at == "prepare"
    assert "refused[" in second.results["prepare"].err
    assert len(w.forge.prs()) == 1
