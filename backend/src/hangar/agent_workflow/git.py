"""A thin Git wrapper: argument lists only, never a shell (spec 010 FR-008)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


class GitError(Exception):
    def __init__(self, args: list[str], code: int, stderr: str) -> None:
        super().__init__(f"git {' '.join(args)} failed ({code}): {stderr.strip()[:500]}")
        self.code = code
        self.stderr = stderr


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env["LC_ALL"] = "C"
    return env


def run(cwd: Path, *args: str, check: bool = True, input_text: str | None = None) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        input=input_text,
        env=_env(),
        check=False,
    )
    if check and proc.returncode != 0:
        raise GitError(list(args), proc.returncode, proc.stderr)
    return proc.stdout


def ok(cwd: Path, *args: str) -> bool:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=_env())
    return proc.returncode == 0


def toplevel(path: Path) -> Path:
    return Path(run(path, "rev-parse", "--show-toplevel").strip())


def remotes(repo: Path) -> list[str]:
    return [r for r in run(repo, "remote").split() if r]


def remote_url(repo: Path, name: str) -> str:
    """The remote as configured (not rewritten by ``insteadOf``) — what the operator set."""
    return run(repo, "config", "--get", f"remote.{name}.url").strip()


def rev(repo: Path, ref: str) -> str | None:
    out = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        cwd=repo,
        capture_output=True,
        text=True,
        env=_env(),
    )
    return out.stdout.strip() or None if out.returncode == 0 else None


def is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    return ok(repo, "merge-base", "--is-ancestor", ancestor, descendant)


def remote_heads(repo: Path, remote: str) -> dict[str, str]:
    out = run(repo, "ls-remote", "--heads", remote)
    heads: dict[str, str] = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/"):
            heads[ref[len("refs/heads/") :]] = sha
    return heads


def status_porcelain(repo: Path, *, untracked: bool = True) -> str:
    mode = "--untracked-files=all" if untracked else "--untracked-files=no"
    return run(repo, "status", "--porcelain=v1", mode)
