"""Validation with the project's own tooling (spec 010 FR-015, FR-008, research D7).

Commands are DISCOVERED by name from the repository's manifests and run as argument lists — no
shell, no command string from the agent, a finding, a suppression reason or a description. The
Hangar agent token is removed from the environment the project's commands run in. Every result is
recorded as passed, failed or skipped-with-reason; nothing is reported as passing that did not run.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from hangar.agent_workflow import git
from hangar.agent_workflow.models import FixDeclaration, ValidationOutcome, ValidationResult

# Kind → manifest names, in the order validation runs.
KINDS: list[tuple[str, tuple[str, ...]]] = [
    ("format", ("format", "fmt")),
    ("lint", ("lint",)),
    ("build", ("build",)),
    ("test", ("test",)),
    ("check", ("check",)),
]
MAKEFILES = ("GNUmakefile", "makefile", "Makefile")
_TARGET = re.compile(r"^([A-Za-z0-9_.-]+)\s*:(?![=:])", re.M)
_SECRET_ENV = ("HANGAR_MCP_TOKEN", "HANGAR_MCP_TOKEN_FILE")
DEFAULT_TIMEOUT = 600.0


@dataclass(frozen=True, slots=True)
class Command:
    kind: str
    argv: tuple[str, ...]
    source: str


def make_targets(worktree: Path) -> tuple[str, set[str]] | None:
    for name in MAKEFILES:
        path = worktree / name
        if path.is_file():
            return name, set(_TARGET.findall(path.read_text(errors="replace")))
    return None


def npm_scripts(worktree: Path) -> set[str]:
    path = worktree / "package.json"
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text())
    except ValueError:
        return set()
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return (
        {k for k, v in scripts.items() if isinstance(v, str)}
        if isinstance(scripts, dict)
        else set()
    )


def discover(worktree: Path) -> dict[str, Command | None]:
    make = make_targets(worktree)
    scripts = npm_scripts(worktree)
    found: dict[str, Command | None] = {}
    for kind, names in KINDS:
        cmd = None
        for n in names:
            if make and n in make[1]:
                cmd = Command(kind, ("make", "--no-print-directory", n), make[0])
                break
            if n in scripts:
                cmd = Command(kind, ("npm", "run", "--silent", n), "package.json")
                break
        found[kind] = cmd
    return found


def _env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _SECRET_ENV}


def run_command(cmd: Command, worktree: Path, timeout: float) -> ValidationResult:
    if shutil.which(cmd.argv[0]) is None:
        return ValidationResult(
            name=cmd.kind,
            source=cmd.source,
            outcome=ValidationOutcome.skipped,
            detail=f"'{cmd.argv[0]}' is not installed, so `{' '.join(cmd.argv)}` could not run.",
        )
    start = time.monotonic()
    try:
        proc = subprocess.run(
            list(cmd.argv),
            cwd=worktree,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_env(),
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return ValidationResult(
            name=cmd.kind,
            source=cmd.source,
            outcome=ValidationOutcome.failed,
            seconds=round(time.monotonic() - start, 2),
            detail=f"`{' '.join(cmd.argv)}` timed out after {int(timeout)} s.",
        )
    tail = (proc.stdout + proc.stderr)[-2000:]
    return ValidationResult(
        name=cmd.kind,
        source=cmd.source,
        outcome=ValidationOutcome.passed if proc.returncode == 0 else ValidationOutcome.failed,
        exit_code=proc.returncode,
        seconds=round(time.monotonic() - start, 2),
        detail=f"$ {' '.join(cmd.argv)}\n{tail}",
    )


def check_specific(worktree: Path, decls: list[FixDeclaration]) -> list[ValidationResult]:
    out = []
    for d in decls:
        problems = []
        for f in d.files:
            p = worktree / f
            if p.is_file() and p.stat().st_size == 0:
                problems.append(f"{f} is empty")
            elif not p.exists():
                problems.append(f"{f} does not exist")
        problems += [
            f"evidence {e} is gone" for e in d.evidence_paths if not (worktree / e).exists()
        ]
        out.append(
            ValidationResult(
                name=f"check:{d.check_id}",
                source="hangar-fix",
                outcome=ValidationOutcome.failed if problems else ValidationOutcome.passed,
                detail="; ".join(problems)
                or "declared files exist and are non-empty; evidence paths present",
            )
        )
    return out


def validate(
    worktree: Path, decls: list[FixDeclaration], timeout: float = DEFAULT_TIMEOUT
) -> list[ValidationResult]:
    results: list[ValidationResult] = []
    for kind, cmd in discover(worktree).items():
        if cmd is None:
            results.append(
                ValidationResult(
                    name=kind,
                    source="-",
                    outcome=ValidationOutcome.skipped,
                    detail=f"the project declares no '{kind}' command (Makefile target or "
                    "package.json script)",
                )
            )
            continue
        results.append(run_command(cmd, worktree, timeout))
    results += check_specific(worktree, decls)
    # Tracked files only: a formatter rewriting committed code matters; build artefacts the
    # project's own .gitignore does not cover are not part of any commit.
    dirty = git.status_porcelain(worktree, untracked=False)
    results.append(
        ValidationResult(
            name="clean-tree",
            source="hangar-fix",
            outcome=ValidationOutcome.failed if dirty else ValidationOutcome.passed,
            detail=(
                "the project's commands changed files after the commit; review them, run "
                "`hangar-fix commit` and validate again:\n" + dirty[:1000]
            )
            if dirty
            else "the committed tree is unchanged by validation",
        )
    )
    return results


def any_failed(results: list[ValidationResult]) -> bool:
    return any(r.outcome is ValidationOutcome.failed for r in results)


def incomplete(results: list[ValidationResult]) -> bool:
    """Validation that never ran the project's tests cannot back a ready-for-review PR."""
    test = next((r for r in results if r.name == "test"), None)
    return test is None or test.outcome is not ValidationOutcome.passed
