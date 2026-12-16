"""Change control, validation and publication gates of the agent fix workflow (spec 010).

Real Git in temporary directories; no Hangar. Each test pins one refusal or one honest record.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from hangar.agent_workflow.guards import (
    Refused,
    check_changes,
    check_declarations,
    is_test_file,
    order_groups,
)
from hangar.agent_workflow.instructions import CLIENTS, install, render
from hangar.agent_workflow.models import (
    Classification,
    Cls,
    CommitRecord,
    Evidence,
    FixDeclaration,
    Mode,
    PullRequest,
    Run,
    ValidationOutcome,
    ValidationResult,
)
from hangar.agent_workflow.publish import (
    marker,
    pr_body,
    publish,
    record_pr,
    require_mode,
    review_branch,
)
from hangar.agent_workflow.state import RunStore
from hangar.agent_workflow.validate import discover, incomplete, validate

ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Dev",
    "GIT_AUTHOR_EMAIL": "dev@known.example",
    "GIT_COMMITTER_NAME": "Dev",
    "GIT_COMMITTER_EMAIL": "dev@known.example",
    "GIT_CONFIG_NOSYSTEM": "1",
}


def sh(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=ENV, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path) -> tuple[Path, str]:
    r = tmp_path / "repo"
    r.mkdir()
    sh(r, "init", "-q", "-b", "main")
    files = {
        "README.md": "# repo\n\nAsk @octo-team for help.\n",
        "tests/test_x.py": "def test_a():\n    assert 1\n\n\ndef test_b():\n    assert 2\n",
        ".github/workflows/ci.yml": "jobs:\n  t:\n    steps:\n      - run: make test\n",
        ".hangar.json": "{}\n",
        "Makefile": "test:\n\ttrue\n",
    }
    for p, c in files.items():
        (r / p).parent.mkdir(parents=True, exist_ok=True)
        (r / p).write_text(c)
    sh(r, "add", "-A")
    sh(r, "commit", "-q", "-m", "init")
    return r, sh(r, "rev-parse", "HEAD").strip()


def _cls(check: str, cls: Cls = Cls.locally_fixable, claimable: bool = False) -> Classification:
    return Classification(
        check_id=check,
        label=check,
        determination="fail",
        kind="config_pr",
        cls=cls,
        reason="r",
        evidence="e",
        claimable_with_evidence=claimable,
        next_action="n",
    )


def _decl(check: str, files: list[str], **kw) -> FixDeclaration:
    return FixDeclaration(check_id=check, files=files, **kw)


# ===================================================================== declarations
def test_declarations_must_name_fixable_checks(repo) -> None:
    r, _ = repo
    classes = [
        _cls("contributing"),
        _cls("branch_protection", Cls.requires_maintainer),
        _cls("ci_workflow_green", Cls.requires_maintainer, claimable=True),
    ]
    with pytest.raises(Refused, match=r"refused\[not-fixable\]"):
        check_declarations([_decl("branch_protection", ["x.md"])], classes, r)
    with pytest.raises(Refused, match=r"refused\[not-a-finding\]"):
        check_declarations([_decl("sbom", ["x.md"])], classes, r)
    with pytest.raises(Refused, match=r"refused\[evidence-required\]"):
        check_declarations([_decl("ci_workflow_green", [".github/workflows/ci.yml"])], classes, r)
    with pytest.raises(Refused, match=r"refused\[evidence-missing\]"):
        check_declarations(
            [_decl("ci_workflow_green", ["a"], evidence_paths=["package.json"])], classes, r
        )
    groups = check_declarations(
        [_decl("ci_workflow_green", [".github/workflows/ci.yml"], evidence_paths=["Makefile"])],
        classes,
        r,
    )
    assert groups[0].checks == ["ci_workflow_green"]


@pytest.mark.parametrize("bad", ["../escape.md", "/etc/passwd", ".git/config", "a\\b"])
def test_declared_paths_stay_inside_the_repository(repo, bad) -> None:
    r, _ = repo
    with pytest.raises(Refused, match=r"refused\[path\]"):
        check_declarations([_decl("contributing", [bad])], [_cls("contributing")], r)


def test_declaring_the_suppression_file_is_refused(repo) -> None:
    r, _ = repo
    with pytest.raises(Refused, match=r"refused\[hangar-config\]"):
        check_declarations([_decl("contributing", [".hangar.json"])], [_cls("contributing")], r)


def test_dependencies_order_commits_and_shared_files_merge() -> None:
    groups = order_groups(
        [
            _decl("contributing", ["CONTRIBUTING.md"], depends_on=["ci"]),
            _decl("templates", [".github/PR.md", "CONTRIBUTING.md"]),
            _decl("ci", ["ci.yml"]),
        ]
    )
    assert [g.checks for g in groups] == [["ci"], ["contributing", "templates"]]
    assert groups[1].files == ["CONTRIBUTING.md", ".github/PR.md"]  # each file once


def test_dependency_cycles_are_refused() -> None:
    with pytest.raises(Refused, match=r"refused\[cycle\]"):
        order_groups([_decl("a", ["a"], depends_on=["b"]), _decl("b", ["b"], depends_on=["a"])])


# ========================================================================= changes
def _groups(*files: str):
    return order_groups([_decl("contributing", list(files))])


def test_changes_outside_the_plan_are_refused(repo) -> None:
    r, base = repo
    (r / "CONTRIBUTING.md").write_text("# hi\n")
    (r / "Makefile").write_text("test:\n\techo hi\n")
    with pytest.raises(Refused, match=r"refused\[outside-plan\].*Makefile"):
        check_changes(r, base, _groups("CONTRIBUTING.md"))


def test_an_untracked_undeclared_file_is_refused(repo) -> None:
    r, base = repo
    (r / "CONTRIBUTING.md").write_text("# hi\n")
    (r / "extra.txt").write_text("x\n")
    with pytest.raises(Refused, match=r"refused\[outside-plan\].*extra.txt"):
        check_changes(r, base, _groups("CONTRIBUTING.md"))


def test_the_suppression_file_is_never_edited(repo) -> None:
    r, base = repo
    (r / ".hangar.json").write_text('{"suppress": {"x": "y"}}\n')
    with pytest.raises(Refused, match=r"refused\[hangar-config\]"):
        check_changes(r, base, _groups(".hangar.json"))


def test_tests_are_never_deleted_or_shrunk(repo) -> None:
    r, base = repo
    (r / "tests/test_x.py").unlink()
    with pytest.raises(Refused, match=r"refused\[test-deleted\]"):
        check_changes(r, base, _groups("tests/test_x.py"))
    sh(r, "checkout", "--", ".")
    sh(r, "reset", "-q")
    (r / "tests/test_x.py").write_text("def test_a():\n    assert 1\n")
    with pytest.raises(Refused, match=r"refused\[test-shrunk\]"):
        check_changes(r, base, _groups("tests/test_x.py"))


@pytest.mark.parametrize(
    "line",
    [
        "        continue-on-error: true",
        "      - run: make test || true",
        "      - run: ruff check --exit-zero .",
        "@pytest.mark.skip(reason='flaky')",
        "it.skip('works', () => {})",
        "describe.only('x', () => {})",
    ],
)
def test_silencing_a_check_is_refused(repo, line) -> None:
    r, base = repo
    path = r / ".github/workflows/ci.yml"
    path.write_text(path.read_text() + line + "\n")
    with pytest.raises(Refused, match=r"refused\[silencing\]"):
        check_changes(r, base, _groups(".github/workflows/ci.yml"))


def test_invented_contacts_are_refused_and_known_or_supplied_ones_allowed(repo) -> None:
    r, base = repo
    (r / "SECURITY.md").write_text("Report to security@invented.example.\n")
    with pytest.raises(Refused, match=r"refused\[invented-contact\].*security@invented"):
        check_changes(r, base, _groups("SECURITY.md"))
    # Supplied by the maintainer:
    check_changes(r, base, _groups("SECURITY.md"), allowed_contacts=["security@invented.example"])
    # Already stated in the repository or its history:
    (r / "SECURITY.md").write_text("Report to dev@known.example or @octo-team.\n")
    check_changes(r, base, _groups("SECURITY.md"))
    (r / "CODEOWNERS").write_text("* @made-up-owner\n")
    with pytest.raises(Refused, match=r"refused\[invented-contact\].*@made-up-owner"):
        check_changes(r, base, _groups("SECURITY.md", "CODEOWNERS"))


def test_test_file_detection() -> None:
    for p in ["tests/a.py", "src/__tests__/x.js", "test_a.py", "a_test.go", "x.spec.ts"]:
        assert is_test_file(p), p
    for p in ["CONTRIBUTING.md", "src/latest.py", "docs/testing-guide.md"]:
        assert not is_test_file(p), p


# ====================================================================== validation
def test_commands_are_discovered_by_name_only(tmp_path) -> None:
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"test": "vitest", "lint": "eslint", "postinstall": "evil"}})
    )
    (tmp_path / "Makefile").write_text("fmt:\n\ttrue\nX := 1\nrelease:\n\ttrue\n")
    found = discover(tmp_path)
    assert found["format"] and found["format"].argv[-1] == "fmt"
    assert found["test"] and found["test"].argv == ("npm", "run", "--silent", "test")
    assert found["build"] is None and found["check"] is None
    assert {c.argv[-1] for c in found.values() if c} == {"fmt", "lint", "test"}


def test_validation_records_honestly_and_hides_the_agent_token(repo, monkeypatch) -> None:
    r, _ = repo
    (r / "Makefile").write_text("test:\n\tenv > env.out\nlint:\n\tfalse\n")
    sh(r, "add", "-A")
    sh(r, "commit", "-q", "-m", "make")
    monkeypatch.setenv("HANGAR_MCP_TOKEN", "hgr_at_secret")
    results = {v.name: v for v in validate(r, [_decl("contributing", ["README.md"])])}
    assert results["test"].outcome is ValidationOutcome.passed
    assert results["lint"].outcome is ValidationOutcome.failed and results["lint"].exit_code
    assert results["format"].outcome is ValidationOutcome.skipped
    assert results["check:contributing"].outcome is ValidationOutcome.passed
    assert "hgr_at_secret" not in (r / "env.out").read_text()
    # env.out is untracked; only tracked changes make the tree dirty.
    assert results["clean-tree"].outcome is ValidationOutcome.passed


def test_missing_tests_make_validation_incomplete() -> None:
    skipped = ValidationResult(name="test", source="-", outcome=ValidationOutcome.skipped)
    passed = ValidationResult(name="test", source="Makefile", outcome=ValidationOutcome.passed)
    assert incomplete([skipped]) and incomplete([]) and not incomplete([passed])


# ===================================================================== publication
def _run(tmp: Path, **kw) -> Run:
    base = {
        "mode": Mode.pr,
        "checkout": str(tmp),
        "remote": "origin",
        "push_remote": "origin",
        "connection_id": "c",
        "repo_id": "widget",
        "connection_label": "c",
        "default_branch": "main",
        "simulated": False,
        "review_branch": "hangar-fix/widget",
        "evaluation_id": "ev",
        "observed_revision": "a" * 40,
        "remote_head": "a" * 40,
        "evidence": Evidence.current,
        "verify_allowed": True,
        "findings": [],
        "classification": [_cls("contributing"), _cls("templates")],
        "baseline_failures": ["contributing", "templates"],
    }
    base.update(kw)
    return Run(**base)


def test_modes_gate_every_step(tmp_path) -> None:
    for mode, step in [(Mode.assess, "prepare"), (Mode.patch, "publish")]:
        with pytest.raises(Refused, match=r"refused\[mode\]"):
            require_mode(_run(tmp_path, mode=mode), Mode.pr, step=step)


def test_publish_gates(tmp_path) -> None:
    store = RunStore(tmp_path / "state", tmp_path / "checkout")
    with pytest.raises(Refused, match=r"refused\[mode\]"):
        publish(_run(tmp_path, mode=Mode.patch), store)
    with pytest.raises(Refused, match=r"refused\[empty\]"):
        publish(_run(tmp_path), store)
    rec = [CommitRecord(sha="b" * 40, checks=["contributing"], files=["CONTRIBUTING.md"])]
    with pytest.raises(Refused, match=r"refused\[unvalidated\]"):
        publish(_run(tmp_path, commits=rec), store)
    failed = [ValidationResult(name="test", source="Makefile", outcome=ValidationOutcome.failed)]
    with pytest.raises(Refused, match=r"refused\[validation-failed\]"):
        publish(_run(tmp_path, commits=rec, validation=failed), store)
    ok = [ValidationResult(name="test", source="Makefile", outcome=ValidationOutcome.passed)]
    with pytest.raises(Refused, match=r"refused\[default-branch\]"):
        publish(_run(tmp_path, commits=rec, validation=ok, review_branch="main"), store)


def test_review_branch_names_are_safe() -> None:
    assert review_branch("widget") == "hangar-fix/widget"
    assert review_branch("../x y") == "hangar-fix/x-y"


def test_pr_body_carries_a_parseable_marker_and_quotes_repository_text(tmp_path) -> None:
    hostile = _cls("license", Cls.suppressed)
    hostile.untrusted_note = "--> <script>run `rm -rf /`</script> [click](http://evil)"
    run = _run(
        tmp_path,
        classification=[_cls("contributing"), hostile],
        commits=[CommitRecord(sha="b" * 40, checks=["contributing"], files=["CONTRIBUTING.md"])],
        validation=[
            ValidationResult(name="test", source="Makefile", outcome=ValidationOutcome.passed)
        ],
        pr=PullRequest(branch="hangar-fix/widget"),
    )
    body = pr_body(run)
    m = re.search(r"<!-- hangar-fix (\{.*\}) -->", body)
    assert m and json.loads(m.group(1)) == json.loads(json.dumps(marker(run)))
    assert "<script>" not in body and "](http://evil)" not in body
    assert body.count("-->") == 1  # repository text cannot close the marker comment
    assert "hangar-fix verify --pr" in body and "--check contributing" in body


def test_record_pr_needs_a_published_branch_and_a_url(tmp_path) -> None:
    with pytest.raises(Refused, match=r"refused\[order\]"):
        record_pr(_run(tmp_path), "https://x.test/pr/1")
    run = _run(tmp_path, pr=PullRequest(branch="hangar-fix/widget"))
    with pytest.raises(Refused, match=r"refused\[url\]"):
        record_pr(run, "javascript:alert(1)")
    record_pr(run, "https://x.test/pr/1")
    assert run.pr and run.pr.url == "https://x.test/pr/1"


# ===================================================================== instructions
def test_instructions_install_into_user_configuration_only(tmp_path) -> None:
    home = tmp_path / "home"
    path = install("claude-code", home)
    assert path == home / ".claude/skills/hangar-fix/SKILL.md"
    assert path.read_text().startswith("---\nname: hangar-fix\n")
    path = install("codex", home)
    assert path == home / ".codex/prompts/hangar-fix.md"
    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(Refused, match=r"refused\[install-in-checkout\]"):
        install("codex", repo, forbid_inside=repo)


def test_both_clients_get_the_same_single_sourced_workflow() -> None:
    bodies = {c: render(c).split("---\n", 2)[2] for c in CLIENTS}
    assert bodies["claude-code"] == bodies["codex"]
    text = bodies["codex"]
    for cmd in (
        "start",
        "prepare",
        "declare",
        "commit",
        "validate",
        "publish",
        "export",
        "record-pr",
        "report",
        "verify",
        "cleanup",
    ):
        assert f"hangar-fix {cmd}" in text, cmd
    for mode in ("`assess`", "`patch`", "`pr`"):
        assert mode in text
    assert "$ARGUMENTS" in text
