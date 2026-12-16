"""Read one evaluation completely, and make sure it describes the code being changed.

FR-005: every page of ``hangar_list_findings`` (all determinations) from ONE evaluation; a cursor
that goes stale restarts the read, at most ``MAX_RESTARTS`` times. FR-006: the evaluation's
``observed_revision`` is compared with the remote default-branch head after a fetch; a mismatch or
a stale snapshot is refreshed once with ``hangar_verify_fix`` when the token may verify, and
otherwise the evidence stays ``stale`` (failures are then blocked, never edited). FR-007: one
``hangar_get_fix_plan`` per confirmed failure.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio

from hangar.agent_workflow import git
from hangar.agent_workflow.hangar import HangarError, Tools
from hangar.agent_workflow.models import Evidence
from hangar.agent_workflow.resolve import Stop

ALL_DETERMINATIONS = [
    "fail",
    "unknown",
    "suppressed",
    "working",
    "pending",
    "remediated",
    "verified_pass",
]
MAX_RESTARTS = 3
MAX_POLLS = 30
MAX_POLL_SLEEP = 5.0
_RESTART_CODES = {"stale_evaluation", "invalid_cursor"}


@dataclass(slots=True)
class Listing:
    page: dict[str, Any]  # the first page: evaluation metadata
    findings: list[dict[str, Any]] = field(default_factory=list)

    @property
    def evaluation_id(self) -> str:
        return str(self.page["evaluation_id"])

    @property
    def failing(self) -> list[str]:
        return [f["check_id"] for f in self.findings if f["determination"] == "fail"]


async def list_all(tools: Tools, connection_id: str, repo_id: str, page_size: int) -> Listing:
    for _ in range(MAX_RESTARTS):
        first = await tools.tool(
            "hangar_list_findings",
            connection_id=connection_id,
            repo_id=repo_id,
            determinations=ALL_DETERMINATIONS,
            limit=page_size,
        )
        listing = Listing(page=first, findings=list(first["findings"]))
        cursor = first.get("next_cursor")
        try:
            while cursor:
                page = await tools.tool(
                    "hangar_list_findings",
                    connection_id=connection_id,
                    repo_id=repo_id,
                    determinations=ALL_DETERMINATIONS,
                    cursor=cursor,
                    limit=page_size,
                )
                if page["evaluation_id"] != listing.evaluation_id:
                    raise HangarError("hangar_list_findings", {"code": "stale_evaluation"})
                listing.findings.extend(page["findings"])
                cursor = page.get("next_cursor")
        except HangarError as exc:
            if exc.code in _RESTART_CODES:
                continue
            raise
        if len(listing.findings) != int(first["total_matching"]):
            continue  # the evaluation changed between pages; read it again
        return listing
    raise Stop(
        f"Hangar's evaluation changed {MAX_RESTARTS} times while its pages were being read. "
        "Wait for the sync to settle and start again."
    )


def fetch_head(repo: Path, remote: str, branch: str) -> str:
    """Fetch the remote default branch into its remote-tracking ref and return its head."""
    git.run(
        repo,
        "fetch",
        "--quiet",
        "--no-tags",
        remote,
        f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}",
    )
    head = git.rev(repo, f"refs/remotes/{remote}/{branch}")
    if head is None:
        raise Stop(f"The remote '{remote}' has no branch '{branch}'.")
    return head


def same_commit(observed: str | None, head: str) -> bool:
    if not observed:
        return False
    a, b = observed.lower(), head.lower()
    return a.startswith(b) or b.startswith(a)


async def verify_and_wait(
    tools: Tools,
    connection_id: str,
    repo_id: str,
    check_ids: list[str],
    expected_revision: str | None,
) -> dict[str, Any]:
    """Start one verification and poll it to a terminal status (bounded, never re-reads)."""
    res = await tools.tool(
        "hangar_verify_fix",
        connection_id=connection_id,
        repo_id=repo_id,
        check_ids=check_ids,
        expected_revision=expected_revision,
    )
    for _ in range(MAX_POLLS):
        if res.get("status") != "pending":
            return res
        await anyio.sleep(min(float(res.get("retry_after_seconds") or 1), MAX_POLL_SLEEP))
        res = await tools.tool(
            "hangar_verify_fix",
            connection_id=connection_id,
            repo_id=repo_id,
            check_ids=check_ids,
            verification_id=res["verification_id"],
        )
    return res


@dataclass(slots=True)
class Assessment:
    listing: Listing
    head: str
    evidence: Evidence
    note: str
    plans: dict[str, dict[str, Any]]


async def assess(
    tools: Tools,
    repo: Path,
    *,
    remote: str,
    connection_id: str,
    repo_id: str,
    default_branch: str,
    verify_allowed: bool,
    page_size: int,
) -> Assessment:
    head = fetch_head(repo, remote, default_branch)
    listing = await list_all(tools, connection_id, repo_id, page_size)
    evidence, note = _judge(listing, head)
    if evidence is Evidence.stale or (
        evidence is Evidence.revision_unconfirmed and listing.page["freshness"]["stale"]
    ):
        if not verify_allowed:
            evidence = Evidence.stale
            note += (
                " This agent token cannot verify, so the evidence cannot be refreshed; ask the "
                "operator to sync the repository (or grant 'verify') and start again."
            )
        else:
            ids = (listing.failing or [f["check_id"] for f in listing.findings])[:32]
            try:
                v = await verify_and_wait(tools, connection_id, repo_id, ids, head)
                refreshed = v.get("fresh_snapshot") is True
            except HangarError as exc:
                refreshed, note = False, f"{note} Refresh refused: {exc}"
            if refreshed:
                listing = await list_all(tools, connection_id, repo_id, page_size)
                evidence, note = _judge(listing, head)
                if evidence is Evidence.current:
                    evidence, note = Evidence.refreshed, "Refreshed by a fresh Hangar read. " + note
            else:
                evidence = Evidence.stale
    plans = await _plans(tools, connection_id, repo_id, listing)
    return Assessment(listing=listing, head=head, evidence=evidence, note=note, plans=plans)


def _judge(listing: Listing, head: str) -> tuple[Evidence, str]:
    page = listing.page
    observed = page.get("observed_revision")
    stale = bool(page["freshness"]["stale"])
    if observed is None:
        reason = page.get("observed_revision_unavailable_reason") or "not reported"
        if stale:
            return Evidence.stale, f"The snapshot is stale and names no revision ({reason})."
        return (
            Evidence.revision_unconfirmed,
            f"Hangar's evaluation names no revision ({reason}); it cannot be matched to the "
            f"checkout's default branch head {head[:12]}.",
        )
    if not same_commit(observed, head):
        return (
            Evidence.stale,
            f"Hangar evaluated {observed[:12]} but the remote default branch is at {head[:12]}.",
        )
    if stale:
        return Evidence.stale, f"Hangar's snapshot of {observed[:12]} is stale."
    return Evidence.current, f"Hangar evaluated the remote default branch head {head[:12]}."


async def _plans(
    tools: Tools, connection_id: str, repo_id: str, listing: Listing
) -> dict[str, dict[str, Any]]:
    plans: dict[str, dict[str, Any]] = {}
    for check_id in listing.failing:
        plans[check_id] = await tools.tool(
            "hangar_get_fix_plan",
            connection_id=connection_id,
            repo_id=repo_id,
            check_id=check_id,
            evaluation_id=listing.evaluation_id,
        )
    return plans
