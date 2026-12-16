"""Change control (spec 010 FR-013, FR-014, research D9).

Two gates. ``check_declarations`` runs before editing: only checks the run classified as fixable —
or claimable with repository evidence that exists — may be declared, paths must stay inside the
repository, dependencies must be declared and acyclic. ``check_changes`` runs before committing:
every changed file must belong to the plan, and no change may silence a check, dilute a test or
add a contact the repository does not already state. Each refusal names its rule.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from hangar.agent_workflow import git
from hangar.agent_workflow.models import Classification, Cls, FixDeclaration


class Refused(Exception):
    """A rule refused the step. ``rule`` is stable and printed as ``refused[<rule>]``."""

    def __init__(self, rule: str, message: str) -> None:
        super().__init__(f"refused[{rule}]: {message}")
        self.rule = rule


HANGAR_CONFIG = ".hangar.json"

SILENCING = [
    (re.compile(r"continue-on-error\s*:\s*['\"]?true", re.I), "continue-on-error: true"),
    (re.compile(r"\|\|\s*(true|:|exit\s+0)\b"), "|| true"),
    (re.compile(r"--exit-zero\b"), "--exit-zero"),
    (re.compile(r"@pytest\.mark\.(skip|skipif|xfail)\b|\bpytest\.(skip|xfail)\("), "pytest skip"),
    (re.compile(r"@unittest\.(skip|expectedFailure)\b"), "unittest skip"),
    (re.compile(r"\b(it|test|describe)\.(skip|only|todo)\(|\bx(it|describe)\("), "js test skip"),
    (re.compile(r"#\[ignore\]|\bt\.Skip\("), "skip marker"),
]
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_HANDLE = re.compile(r"(?<![\w.@/-])@[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:/[A-Za-z0-9._-]+)?")
_TEXT_SUFFIXES = {"", ".md", ".markdown", ".txt", ".rst", ".adoc"}
_TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs", "testing"}


def is_test_file(path: str) -> bool:
    p = PurePosixPath(path)
    if any(part.lower() in _TEST_DIRS for part in p.parts[:-1]):
        return True
    name = p.name.lower()
    return (
        name.startswith("test_")
        or re.search(r"_test\.[a-z0-9]+$", name) is not None
        or re.search(r"\.(test|spec)\.[a-z0-9]+$", name) is not None
    )


def safe_path(path: str) -> str:
    p = PurePosixPath(path)
    if not path or p.is_absolute() or ".." in p.parts or "\\" in path or p.parts[0] == ".git":
        raise Refused("path", f"'{path}' must be a relative path inside the repository.")
    return str(p)


# ===================================================================== declarations
@dataclass(slots=True)
class Group:
    checks: list[str]
    files: list[str]
    summaries: list[str]


def check_declarations(
    decls: list[FixDeclaration], classification: list[Classification], worktree: Path
) -> list[Group]:
    by_id = {c.check_id: c for c in classification}
    seen: set[str] = set()
    for d in decls:
        if d.check_id in seen:
            raise Refused("duplicate", f"'{d.check_id}' is declared twice.")
        seen.add(d.check_id)
        c = by_id.get(d.check_id)
        if c is None:
            raise Refused("not-a-finding", f"'{d.check_id}' is not a failing check of this run.")
        if c.cls is not Cls.locally_fixable:
            if not c.claimable_with_evidence:
                raise Refused(
                    "not-fixable",
                    f"'{d.check_id}' is {c.cls.value}: {c.reason} It cannot be fixed in the "
                    "repository by this workflow.",
                )
            if not d.evidence_paths:
                raise Refused(
                    "evidence-required",
                    f"'{d.check_id}' needs repository evidence: list the files that justify the "
                    "change in evidence_paths.",
                )
        for e in d.evidence_paths:
            if not (worktree / safe_path(e)).is_file():
                raise Refused("evidence-missing", f"evidence path '{e}' does not exist.")
        for f in d.files:
            if PurePosixPath(safe_path(f)).name == HANGAR_CONFIG:
                raise Refused(
                    "hangar-config", "the workflow never edits .hangar.json (suppressions)."
                )
        for dep in d.depends_on:
            if dep not in {x.check_id for x in decls}:
                raise Refused("dependency", f"'{d.check_id}' depends on undeclared '{dep}'.")
    return order_groups(decls)


def order_groups(decls: list[FixDeclaration]) -> list[Group]:
    """Merge declarations that share a file (one edit, one commit), then order by dependency."""
    parent = {d.check_id: d.check_id for d in decls}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    owner: dict[str, str] = {}
    for d in decls:
        for f in d.files:
            key = safe_path(f)
            if key in owner:
                parent[find(d.check_id)] = find(owner[key])
            else:
                owner[key] = d.check_id
    members: dict[str, list[FixDeclaration]] = {}
    for d in decls:
        members.setdefault(find(d.check_id), []).append(d)
    deps: dict[str, set[str]] = {r: set() for r in members}
    for root, ds in members.items():
        for d in ds:
            for dep in d.depends_on:
                if find(dep) != root:
                    deps[root].add(find(dep))
    ordered: list[str] = []
    state: dict[str, int] = {}

    def visit(r: str) -> None:
        if state.get(r) == 2:
            return
        if state.get(r) == 1:
            raise Refused("cycle", "the declared fixes depend on each other in a cycle.")
        state[r] = 1
        for dep in sorted(deps[r]):
            visit(dep)
        state[r] = 2
        ordered.append(r)

    for r in sorted(members, key=lambda r: [d.check_id for d in decls].index(r)):
        visit(r)
    groups = []
    for r in ordered:
        ds = members[r]
        files: list[str] = []
        for d in ds:
            files += [safe_path(f) for f in d.files if safe_path(f) not in files]
        groups.append(
            Group(
                checks=[d.check_id for d in ds],
                files=files,
                summaries=[d.summary for d in ds if d.summary],
            )
        )
    return groups


# ========================================================================= changes
def changed_files(worktree: Path, base: str) -> list[tuple[str, str]]:
    """(status, path) of every change vs ``base``, tracked or not. Stages in the worktree."""
    git.run(worktree, "add", "-A")
    out = git.run(worktree, "diff", "--cached", "--no-renames", "--name-status", base)
    rows = []
    for line in out.splitlines():
        status, _, path = line.partition("\t")
        rows.append((status[:1], path))
    return rows


def _added_lines(worktree: Path, base: str, path: str) -> list[str]:
    out = git.run(worktree, "diff", "--cached", "--no-renames", "-U0", base, "--", path)
    return [
        line[1:] for line in out.splitlines() if line.startswith("+") and not line.startswith("+++")
    ]


_ANY_HANDLE = re.compile(r"@[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:/[A-Za-z0-9._-]+)?")


def _known_contacts(worktree: Path, base: str) -> set[str]:
    """Every e-mail address and @handle the base tree or its history already states."""
    corpus = git.run(worktree, "grep", "-I", "-h", "-F", "@", base, check=False)
    corpus += git.run(worktree, "log", "--format=%ae %ce", base, check=False)
    known = {m.lower() for m in _EMAIL.findall(corpus)}
    known |= {m.lower() for m in _ANY_HANDLE.findall(_EMAIL.sub(" ", corpus))}
    return known


def contacts_in(lines: Iterable[str], path: str) -> set[str]:
    found: set[str] = set()
    text_file = PurePosixPath(path).suffix.lower() in _TEXT_SUFFIXES
    for line in lines:
        found.update(m.lower() for m in _EMAIL.findall(line))
        if text_file:
            stripped = _EMAIL.sub(" ", line)
            found.update(m.lower() for m in _HANDLE.findall(stripped))
    return found


def check_changes(
    worktree: Path,
    base: str,
    groups: list[Group],
    *,
    allowed_contacts: Iterable[str] = (),
) -> list[tuple[str, str]]:
    planned = {f for g in groups for f in g.files}
    rows = changed_files(worktree, base)
    if not rows:
        raise Refused("nothing-changed", "no file differs from the base; nothing to commit.")
    allowed = {c.lower().lstrip("@") for c in allowed_contacts}
    known: set[str] | None = None
    for status, path in rows:
        if PurePosixPath(path).name == HANGAR_CONFIG:
            raise Refused(
                "hangar-config", f"{path}: the workflow never edits suppressions or policy."
            )
        if path not in planned:
            raise Refused(
                "outside-plan",
                f"{path} changed but no declared fix lists it. Revert it, or declare it.",
            )
        if is_test_file(path):
            if status == "D":
                raise Refused("test-deleted", f"{path}: a fix never deletes a test.")
            if status == "M":
                before = git.run(worktree, "show", f"{base}:{path}").count("\n")
                after = (worktree / path).read_text(errors="replace").count("\n")
                if after < before:
                    raise Refused("test-shrunk", f"{path}: a fix never removes test lines.")
        added = _added_lines(worktree, base, path) if status != "D" else []
        for line in added:
            for pattern, name in SILENCING:
                if pattern.search(line):
                    raise Refused(
                        "silencing",
                        f"{path}: adds '{name}', which hides a failure instead of fixing it.",
                    )
        new = contacts_in(added, path)
        if new:
            if known is None:
                known = _known_contacts(worktree, base)
            for contact in sorted(new):
                bare = contact.lstrip("@")
                if bare in allowed or contact in known:
                    continue
                raise Refused(
                    "invented-contact",
                    f"{path}: adds '{contact}', which appears nowhere in the repository or its "
                    "history. Ask the maintainer and pass it with --contact.",
                )
    return rows
