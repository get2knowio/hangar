"""Modes, isolation and gates end to end (spec 010 US2, US3; SC-002).

Assessment only changes nothing; patch mode never pushes; a dirty checkout survives untouched;
failing tests keep the change out of any PR; no safe change means no PR; an edit outside the plan
is refused.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tests.e2e_agent_workflow.agent import ScriptedAgent
from tests.e2e_agent_workflow.fixture import (
    WIDGET_BROKEN,
    fixture_hangar,
    git,
    mixed_world,
    widget_files,
)


@pytest.fixture
def hangar(monkeypatch, tmp_path):
    with fixture_hangar(monkeypatch, tmp_path) as ctx:
        yield ctx


def _world(monkeypatch, tmp_path, hangar, **kw):
    api, live, provider = hangar
    return mixed_world(monkeypatch, tmp_path, api, live, provider, **kw)


def _fingerprint(world, checkout: Path, remote) -> dict:
    files = {
        str(p.relative_to(checkout)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(checkout.rglob("*"))
        if p.is_file() and ".git" not in p.relative_to(checkout).parts
    }
    return {
        "files": files,
        "status": git(checkout, "status", "--porcelain=v1", "--untracked-files=all", env=world.env),
        "index": git(checkout, "diff", "--cached", env=world.env),
        "branch": git(checkout, "rev-parse", "--abbrev-ref", "HEAD", env=world.env),
        "local_refs": git(checkout, "for-each-ref", "refs/heads", "refs/stash", env=world.env),
        "remote_refs": git(remote.bare, "for-each-ref", env=world.env),
        "worktrees": git(checkout, "worktree", "list", "--porcelain", env=world.env),
    }


def test_assessment_only_changes_nothing(monkeypatch, tmp_path, hangar) -> None:
    w, remote, _ = _world(monkeypatch, tmp_path, hangar)
    checkout = w.clone(remote)
    before = _fingerprint(w, checkout, remote)

    result = ScriptedAgent(w, remote, checkout).run("assess")
    assert result.start.code == 0, result.start.err
    assert "assess mode" in result.start.out

    assert _fingerprint(w, checkout, remote) == before
    assert w.forge.prs() == []
    rows = {r["check_id"]: r for r in w.report(checkout)["rows"]}
    assert rows["contributing"]["reason"].startswith("Assessment only")
    assert {r["status"] for r in rows.values()} == {"deferred"}
    # Every later step refuses in assessment mode.
    for step in (["prepare"], ["publish"], ["export"]):
        res = w.cli(checkout, *step)
        assert res.code == 4 and "refused[mode]" in res.err, res
    assert _fingerprint(w, checkout, remote) == before
    # The run's files live in the state directory, outside the checkout.
    assert not any(p.name in {"run.json", "report.md"} for p in checkout.rglob("*"))


def test_patch_mode_exports_and_never_pushes(monkeypatch, tmp_path, hangar) -> None:
    w, remote, _ = _world(monkeypatch, tmp_path, hangar)
    checkout = w.clone(remote)
    remote_refs = git(remote.bare, "for-each-ref", env=w.env)

    result = ScriptedAgent(w, remote, checkout).run("patch")
    assert result.stopped_at is None, {k: v.err for k, v in result.results.items()}
    state = w.run_state(checkout)
    patch = Path(state["patch_file"])
    assert patch.is_file() and "CONTRIBUTING.md" in patch.read_text()
    assert not patch.resolve().is_relative_to(checkout.resolve())
    res = w.cli(checkout, "publish")
    assert res.code == 4 and "refused[mode]" in res.err
    assert git(remote.bare, "for-each-ref", env=w.env) == remote_refs
    assert w.forge.prs() == []
    rows = {r["check_id"]: r for r in w.report(checkout)["rows"]}
    assert rows["contributing"]["status"] == "local_success"
    assert git(checkout, "status", "--porcelain", env=w.env) == ""


def test_dirty_checkout_is_preserved(monkeypatch, tmp_path, hangar) -> None:
    w, remote, _ = _world(monkeypatch, tmp_path, hangar)
    checkout = w.clone(remote)
    (checkout / "README.md").write_text("# widget\n\nwork in progress, not committed\n")
    (checkout / "notes.txt").write_text("my scratch notes\n")
    (checkout / "widget.py").write_text("def add(a, b):\n    return b + a\n")
    git(checkout, "add", "widget.py", env=w.env)
    before = _fingerprint(w, checkout, remote)

    result = ScriptedAgent(w, remote, checkout).run("pr")
    assert result.stopped_at is None, {k: v.err for k, v in result.results.items()}

    after = _fingerprint(w, checkout, remote)
    for key in ("files", "status", "index", "branch", "worktrees"):
        assert after[key] == before[key], key
    assert "refs/stash" not in after["local_refs"]
    pr = w.forge.prs()[0]
    changed = git(remote.bare, "diff", "--name-only", f"main...{pr['head']}", env=w.env).split()
    assert not {"README.md", "notes.txt", "widget.py"} & set(changed)


def test_failed_tests_keep_the_change_out_of_any_pr(monkeypatch, tmp_path, hangar) -> None:
    w, remote, _ = _world(monkeypatch, tmp_path, hangar, files=widget_files(widget=WIDGET_BROKEN))
    checkout = w.clone(remote)

    result = ScriptedAgent(w, remote, checkout).run("pr")
    assert result.stopped_at == "validate"
    assert result.results["validate"].code == 1
    state = w.run_state(checkout)
    test = next(v for v in state["validation"] if v["name"] == "test")
    assert test["outcome"] == "failed" and test["exit_code"] != 0
    res = w.cli(checkout, "publish")
    assert res.code == 4 and "refused[validation-failed]" in res.err
    assert w.forge.prs() == []
    assert "hangar-fix/widget" not in git(remote.bare, "for-each-ref", env=w.env)
    assert Path(w.run_state(checkout)["patch_file"]).is_file()  # kept as a local patch
    rows = {r["check_id"]: r for r in w.report(checkout)["rows"]}
    assert rows["contributing"]["status"] == "deferred"
    assert "Validation failed" in rows["contributing"]["reason"]


def test_no_safe_change_means_no_pr(monkeypatch, tmp_path, hangar) -> None:
    files = widget_files(ci=widget_files()[".github/workflows/ci.yml"].replace("tset", "test"))
    files["CONTRIBUTING.md"] = "# Contributing\n\nRun `make test`.\n"
    files[".github/PULL_REQUEST_TEMPLATE.md"] = "## Summary\n"
    w, remote, _ = _world(monkeypatch, tmp_path, hangar, files=files)
    checkout = w.clone(remote)

    result = ScriptedAgent(w, remote, checkout).run("pr")
    assert result.start.code == 0, result.start.err
    assert result.stopped_at == "prepare"
    assert "refused[no-safe-change]" in result.results["prepare"].err
    assert w.forge.prs() == []
    assert "hangar-fix/" not in git(remote.bare, "for-each-ref", env=w.env)
    classes = {c["cls"] for c in w.run_state(checkout)["classification"]}
    assert "locally_fixable" not in classes and "requires_maintainer" in classes


def test_edits_outside_the_plan_are_refused(monkeypatch, tmp_path, hangar) -> None:
    w, remote, _ = _world(monkeypatch, tmp_path, hangar)
    checkout = w.clone(remote)
    agent = ScriptedAgent(w, remote, checkout)

    result = agent.run("pr", extra_edits={"widget.py": "def add(a, b):\n    return 5\n"})
    assert result.stopped_at == "commit"
    assert "refused[outside-plan]" in result.results["commit"].err
    assert "widget.py" in result.results["commit"].err
    assert w.forge.prs() == []

    # Declaring the suppression file is refused before anything is edited.
    w.cli(checkout, "cleanup", "--force")
    result = agent.run("pr", extra_declared={"templates": [".hangar.json"]})
    assert result.stopped_at == "declare"
    assert "refused[hangar-config]" in result.results["declare"].err
