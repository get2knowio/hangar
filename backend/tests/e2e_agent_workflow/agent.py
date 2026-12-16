"""A scripted stand-in for the coding agent (spec 010 e2e).

It follows ``instructions.md`` literally: start → search the forge for PRs that already cover a
check → prepare → declare → edit in the worktree → commit → validate → export or publish → open
ONE PR with its own forge access → record it → clean up. Its "judgement" is a fixed set of
recipes for the checks it knows how to fix; everything else it leaves as the report says.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests.e2e_agent_workflow.fixture import CliResult, Remote, World


@dataclass
class Recipe:
    files: dict[str, str]  # path -> new content
    depends_on: list[str] = field(default_factory=list)
    evidence_paths: list[str] = field(default_factory=list)
    summary: str = ""


def fix_ci(worktree: Path) -> str:
    text = (worktree / ".github/workflows/ci.yml").read_text()
    return text.replace("run: make tset", "run: make test")


RECIPES: dict[str, Any] = {
    # Beyond Hangar's templates: Hangar only reports CI; the repo's Makefile declares `test`.
    "ci_workflow_green": lambda wt: Recipe(
        files={".github/workflows/ci.yml": fix_ci(wt)},
        evidence_paths=["Makefile", ".github/workflows/ci.yml"],
        summary="Run the test target the Makefile declares (`make test`) instead of `make tset`.",
    ),
    "contributing": lambda wt: Recipe(
        files={
            "CONTRIBUTING.md": "# Contributing\n\nRun `make lint` and `make test` before opening "
            "a pull request. CI runs `make test` on every push and pull request.\n"
        },
        depends_on=["ci_workflow_green"],
        summary="Document the project's declared lint and test commands.",
    ),
    "templates": lambda wt: Recipe(
        files={
            ".github/PULL_REQUEST_TEMPLATE.md": "## Summary\n\n## Testing\n\n- [ ] `make test` "
            "passes\n"
        },
        summary="Add a pull request template.",
    ),
}


@dataclass
class AgentRun:
    start: CliResult
    results: dict[str, CliResult] = field(default_factory=dict)
    pr: dict[str, Any] | None = None
    stopped_at: str | None = None


class ScriptedAgent:
    def __init__(self, world: World, remote: Remote, checkout: Path) -> None:
        self.world = world
        self.remote = remote
        self.checkout = checkout

    def cli(self, *args: str) -> CliResult:
        return self.world.cli(self.checkout, *args)

    def covered_from_forge(self) -> list[str]:
        """Instructions step 1: find open PRs (on the agent's own forge) that address a check."""
        flags = []
        for pr in self.world.forge.open_prs():
            if pr["repo"] != self.remote.name:
                continue
            m = re.search(r"<!-- hangar-fix (\{.*\}) -->", pr["body"])
            if m is None:
                continue
            for check in json.loads(m.group(1))["checks"]:
                flags += ["--covered", f"{check}={pr['url']}"]
        return flags

    def fixable(self) -> list[str]:
        state = self.world.run_state(self.checkout)
        out = []
        for c in state["classification"]:
            if c["check_id"] not in RECIPES:
                continue
            if c["cls"] == "locally_fixable" or c["claimable_with_evidence"]:
                out.append(c["check_id"])
        return out

    def run(
        self,
        mode: str,
        *,
        extra_start: list[str] | None = None,
        extra_edits: dict[str, str | None] | None = None,
        extra_declared: dict[str, list[str]] | None = None,
    ) -> AgentRun:
        start = self.cli("start", "--mode", mode, "--page-size", "10", *(extra_start or []))
        result = AgentRun(start=start)
        if start.code != 0:
            result.stopped_at = "start"
            return result
        covered = self.covered_from_forge()
        if covered:
            start = self.cli(
                "start", "--mode", mode, "--page-size", "10", *(extra_start or []), *covered
            )
            result.start = start
        if mode == "assess":
            return result

        def step(name: str, *args: str) -> bool:
            res = self.cli(name, *args)
            result.results[name] = res
            if res.code != 0:
                result.stopped_at = name
                return False
            return True

        if not step("prepare"):
            return result
        wt = Path(self.world.run_state(self.checkout)["worktree"])
        fixes = []
        edits: dict[str, str | None] = {}
        for check in self.fixable():
            recipe: Recipe = RECIPES[check](wt)
            entry: dict[str, Any] = {
                "check_id": check,
                "files": list(recipe.files),
                "depends_on": recipe.depends_on,
                "summary": recipe.summary,
            }
            if recipe.evidence_paths:
                entry["evidence_paths"] = recipe.evidence_paths
            fixes.append(entry)
            edits.update(recipe.files)
        for check, files in (extra_declared or {}).items():
            next(f for f in fixes if f["check_id"] == check)["files"] += files
        declaration = self.world.tmp / "declaration.json"  # outside the repository
        declaration.write_text(json.dumps({"fixes": fixes}))
        if not step("declare", "--file", str(declaration)):
            return result
        for path, content in {**edits, **(extra_edits or {})}.items():
            target = wt / path
            if content is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
        if not step("commit"):
            return result
        if not step("validate"):
            step("export")
            result.stopped_at = "validate"
            return result
        if mode == "patch":
            step("export")
            return result
        if not step("publish"):
            return result
        rd = self.world.run_dir(self.checkout)
        state = self.world.run_state(self.checkout)
        pr = self.world.forge.open_pr(
            self.remote,
            head=state["pr"]["branch"],
            base=state["default_branch"],
            title=(rd / "pr-title.txt").read_text().strip(),
            body=(rd / "pr-body.md").read_text(),
            draft=state["pr"]["draft"],
        )
        result.pr = pr
        step("record-pr", pr["url"])
        step("cleanup")
        return result
