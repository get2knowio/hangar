"""Which Hangar repository, remote and connection this checkout is (spec 010 FR-004).

Every remote is resolved with ``hangar_resolve_repo``. The run stops — before anything is
edited — whenever the answer is not one repository on one connection through a remote the
operator would expect: Hangar's own ambiguity across connections, two remotes naming different
repositories, a fork (``origin`` not in Hangar's inventory while another remote is), or nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hangar.agent_workflow import git
from hangar.agent_workflow.hangar import HangarError, Tools


class Stop(Exception):
    """The operator must decide something; the message names the flag to pass."""

    def __init__(self, message: str, candidates: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.candidates = candidates or []


@dataclass(slots=True)
class RemoteAnswer:
    remote: str
    result: dict[str, Any] | None = None
    error: str | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class Resolution:
    remote: str
    push_remote: str
    result: dict[str, Any]
    answers: list[RemoteAnswer]


async def _answer(tools: Tools, repo: Path, remote: str, connection: str | None) -> RemoteAnswer:
    try:
        url = git.remote_url(repo, remote)
    except git.GitError:
        return RemoteAnswer(remote, error="no URL configured")
    try:
        res = await tools.tool("hangar_resolve_repo", remote_url=url, connection_id=connection)
    except HangarError as exc:
        return RemoteAnswer(remote, error=exc.code, candidates=exc.candidates)
    return RemoteAnswer(remote, result=res)


def decide(
    answers: list[RemoteAnswer],
    *,
    remote: str | None,
    push_remote: str | None,
    all_remotes: list[str],
) -> Resolution:
    """Pure decision over the per-remote answers (unit-tested without Hangar)."""
    if push_remote is not None and push_remote not in all_remotes:
        raise Stop(f"--push-remote '{push_remote}' is not a remote of this checkout.")
    ambiguous = [a for a in answers if a.error == "ambiguous_remote"]
    if ambiguous:
        a = ambiguous[0]
        raise Stop(
            f"Remote '{a.remote}' matches repositories on several Hangar connections. Rerun with "
            "--connection set to one of the candidates.",
            a.candidates,
        )
    resolved = [a for a in answers if a.result is not None]
    if not resolved:
        detail = ", ".join(f"{a.remote}: {a.error}" for a in answers) or "no remotes"
        raise Stop(
            f"No remote of this checkout resolves to a repository in this token's Hangar "
            f"inventory ({detail}). Check the remote, or ask the operator to sync the repository "
            "and include its connection in the agent token."
        )
    repos = {(a.result["connection_id"], a.result["repo_id"]) for a in resolved if a.result}
    if len(repos) > 1:
        names = ", ".join(
            f"{a.remote} → {a.result['connection_id']}/{a.result['repo_id']}"
            for a in resolved
            if a.result
        )
        raise Stop(
            f"The remotes resolve to different Hangar repositories ({names}). Rerun with --remote "
            "naming the intended upstream.",
            [a.result for a in resolved if a.result],
        )
    if remote is None:
        found = [a.remote for a in resolved]
        unresolved_origin = "origin" in all_remotes and "origin" not in found
        if unresolved_origin and push_remote is None:
            raise Stop(
                f"'origin' is not in Hangar's inventory but '{found[0]}' is: this looks like a "
                f"fork. Rerun with --remote {found[0]} and --push-remote naming where the review "
                "branch may be pushed (your fork or the upstream)."
            )
        chosen = next((a for a in resolved if a.remote == "origin"), None) or (
            resolved[0] if len(resolved) == 1 else None
        )
        if chosen is None:
            raise Stop(
                "Several remotes resolve to this repository and none is 'origin'. Rerun with "
                f"--remote (one of: {', '.join(found)})."
            )
    else:
        chosen = next((a for a in resolved if a.remote == remote), None)
        if chosen is None:
            raise Stop(f"Remote '{remote}' does not resolve to a repository in Hangar.")
    assert chosen.result is not None
    return Resolution(
        remote=chosen.remote,
        push_remote=push_remote or chosen.remote,
        result=chosen.result,
        answers=answers,
    )


async def resolve(
    tools: Tools,
    repo: Path,
    *,
    remote: str | None,
    push_remote: str | None,
    connection: str | None,
) -> Resolution:
    all_remotes = git.remotes(repo)
    if remote is not None and remote not in all_remotes:
        raise Stop(f"--remote '{remote}' is not a remote of this checkout.")
    names = [remote] if remote is not None else all_remotes
    answers = [await _answer(tools, repo, r, connection) for r in names]
    return decide(answers, remote=remote, push_remote=push_remote, all_remotes=all_remotes)
