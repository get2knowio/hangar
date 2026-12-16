"""Post-merge verification from a PR link and check ids alone (spec 010 FR-020, research D11).

No run state and no chat history: the merged review commits are found in the default branch's
history by their ``Hangar-Check`` trailers (or the review branch is checked for ancestry), so an
unmerged PR is refused as "awaiting review" before Hangar is asked anything. Hangar reads the
repository afresh at the merged head (``expected_revision``); only its ``verified_pass`` with a
confirmed revision is reported as provider-verified.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hangar.agent_workflow import git
from hangar.agent_workflow.evidence import fetch_head, list_all, verify_and_wait
from hangar.agent_workflow.guards import Refused
from hangar.agent_workflow.hangar import Tools
from hangar.agent_workflow.models import Status
from hangar.agent_workflow.publish import review_branch
from hangar.agent_workflow.report import cell
from hangar.agent_workflow.resolve import resolve


@dataclass(slots=True)
class VerifyRow:
    check_id: str
    status: Status
    before: str
    after: str
    note: str


@dataclass(slots=True)
class VerifyReport:
    pr: str
    connection_id: str
    repo_id: str
    merged_revision: str
    revision_status: str
    outcome: str
    rows: list[VerifyRow]
    persistent: list[str]
    new_failures: list[str]
    remaining: list[str]
    baseline_known: bool
    guidance: str
    tool_calls: list[str] = field(default_factory=list)

    def all_verified(self) -> bool:
        return all(r.status is Status.provider_verified for r in self.rows)

    def as_dict(self) -> dict[str, Any]:
        return {
            "pr": self.pr,
            "connection_id": self.connection_id,
            "repo_id": self.repo_id,
            "merged_revision": self.merged_revision,
            "revision_status": self.revision_status,
            "outcome": self.outcome,
            "rows": [
                {
                    "check_id": r.check_id,
                    "status": r.status.value,
                    "before": r.before,
                    "after": r.after,
                    "note": r.note,
                }
                for r in self.rows
            ],
            "persistent_failures": self.persistent,
            "new_failures": self.new_failures,
            "remaining_failures": self.remaining,
            "baseline_known": self.baseline_known,
            "guidance": self.guidance,
            "tool_calls": self.tool_calls,
        }

    def markdown(self) -> str:
        lines = [
            f"# hangar-fix verification — {self.repo_id}",
            "",
            f"PR {self.pr}; merged default-branch head `{self.merged_revision[:12]}` "
            f"(revision {self.revision_status}); Hangar outcome **{self.outcome}**.",
            "",
            "| Check | Status | Before → after | Note |",
            "|---|---|---|---|",
        ]
        lines += [
            f"| `{r.check_id}` | {r.status.value} | {r.before} → {r.after} | {cell(r.note)} |"
            for r in self.rows
        ]
        lines += [
            "",
            f"- Persistent failures: {', '.join(self.persistent) or 'none'}",
            f"- Newly introduced failures: {', '.join(self.new_failures) or 'none'}"
            + ("" if self.baseline_known else " (no baseline recorded; cannot tell new from old)"),
            f"- All remaining failures: {', '.join(self.remaining) or 'none'}",
            "",
            self.guidance,
            "",
        ]
        return "\n".join(lines)


def merged_review_commits(repo: Path, head: str) -> list[tuple[str, list[str], list[str]]]:
    """(sha, checks, baseline) of every workflow commit in the default branch, newest first."""
    out = git.run(
        repo,
        "log",
        "--format=%H%x00%(trailers:key=Hangar-Check,valueonly,separator=%x2C)%x00"
        "%(trailers:key=Hangar-Baseline,valueonly,separator=%x2C)%x1e",
        head,
    )
    commits = []
    for record in out.split("\x1e"):
        parts = record.strip("\n").split("\x00")
        if len(parts) != 3 or not parts[1].strip():
            continue
        split = [[v.strip() for v in p.split(",") if v.strip()] for p in parts[1:]]
        commits.append((parts[0].strip(), split[0], split[1]))
    return commits


def merged_evidence(
    repo: Path, push_remote: str, branch: str, head: str, checks: list[str]
) -> list[str] | None:
    """The baseline failures the merged review commits recorded (None: none recorded).

    Refuses ("awaiting review") unless every requested check has a merged review commit and the
    review branch, if it still exists, is merged.
    """
    heads = git.remote_heads(repo, push_remote)
    sha = heads.get(branch)
    if sha is not None:
        git.run(
            repo,
            "fetch",
            "--quiet",
            "--no-tags",
            push_remote,
            f"+refs/heads/{branch}:refs/remotes/{push_remote}/{branch}",
        )
        if not git.is_ancestor(repo, sha, head):
            raise Refused(
                "awaiting-review",
                f"{branch} is not merged into the default branch yet; the change is awaiting "
                "review. Hangar was not asked (verification before the merge cannot pass).",
            )
    commits = [c for c in merged_review_commits(repo, head) if set(c[1]) & set(checks)]
    merged = {check for c in commits for check in c[1]}
    missing = [c for c in checks if c not in merged]
    if missing:
        raise Refused(
            "awaiting-review",
            f"no merged commit on the default branch carries a fix for {', '.join(missing)}; the "
            "change is not merged (or was merged without its Hangar-Check trailers). Hangar was "
            "not asked.",
        )
    raw = [b for c in commits for b in c[2]]
    if not raw:
        return None
    return sorted({b for b in raw if b != "-"})


async def verify(
    tools: Tools,
    repo: Path,
    *,
    pr: str,
    checks: list[str],
    remote: str | None,
    push_remote: str | None,
    connection: str | None,
    page_size: int = 100,
) -> VerifyReport:
    res = await resolve(tools, repo, remote=remote, push_remote=push_remote, connection=connection)
    cid, rid = res.result["connection_id"], res.result["repo_id"]
    head = fetch_head(repo, res.remote, res.result["default_branch"])
    baseline = merged_evidence(repo, res.push_remote, review_branch(rid), head, checks)
    v = await verify_and_wait(tools, cid, rid, checks, head)
    revision = (v.get("revision") or {}).get("status", "unconfirmed")
    rows = []
    for c in v.get("checks", []):
        after = (c.get("after") or {}).get("determination", "?")
        verdict = c.get("verdict")
        if (
            verdict == "verified_pass"
            and revision == "confirmed"
            and v.get("status") == "completed"
        ):
            status = Status.provider_verified
        elif verdict == "still_failing" and revision == "confirmed":
            status = Status.still_failing
        else:
            status = Status.inconclusive
        rows.append(
            VerifyRow(
                check_id=c["check_id"],
                status=status,
                before=c["before"]["determination"],
                after=after,
                note=c.get("note", ""),
            )
        )
    if v.get("status") != "completed":
        rows = [
            VerifyRow(cid_, Status.inconclusive, "?", "?", f"verification {v.get('status')}")
            for cid_ in checks
        ]
    listing = await list_all(tools, cid, rid, page_size)
    remaining = listing.failing
    persistent = [r.check_id for r in rows if r.status is not Status.provider_verified]
    new = (
        [f for f in remaining if f not in baseline and f not in checks]
        if baseline is not None
        else []
    )
    return VerifyReport(
        pr=pr,
        connection_id=cid,
        repo_id=rid,
        merged_revision=head,
        revision_status=str(revision),
        outcome=str(v.get("outcome") or v.get("status")),
        rows=rows,
        persistent=persistent,
        new_failures=new,
        remaining=remaining,
        baseline_known=baseline is not None,
        guidance=str(v.get("guidance", "")),
        tool_calls=list(tools.calls),
    )
