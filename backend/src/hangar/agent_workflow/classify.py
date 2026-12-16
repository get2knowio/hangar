"""Classify every finding (spec 010 FR-009–FR-012, research D6).

Each confirmed failure lands in exactly one of four classes; every other determination is kept
visible in its own section and is never offered as fixable or passing. The rules read Hangar's
structured fields (determination, the plan's native kind, ``open_pr_url``) — never display text.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from hangar.agent_workflow.models import Classification, Cls, Evidence

# Workflow policy from the prompt, not check definitions: licence selection is always the
# maintainer's; ownership and security contacts need a decision unless the repository shows it.
ALWAYS_MAINTAINER = frozenset({"license"})
DECISION_NEEDED = frozenset({"codeowners", "security_md"})
OPERATOR_KINDS = frozenset({"settings_patch", "deep_link"})

_SECTION = {
    "unknown": Cls.unknown,
    "suppressed": Cls.suppressed,
    "working": Cls.working,
    "remediated": Cls.remediated,
}


def _verify_hint(check_id: str) -> str:
    """How to confirm a change the workflow did not make (a setting, a Hangar PR, another PR)."""
    return (
        f"then ask Hangar for a fresh read (`hangar_verify_fix`, check_ids=['{check_id}']) once "
        "it is in effect"
    )


def classify(
    findings: list[dict[str, Any]],
    plans: Mapping[str, Mapping[str, Any]],
    *,
    evidence: Evidence,
    covered: Mapping[str, str],
) -> list[Classification]:
    """``covered`` maps check id → PR/branch reference found outside Hangar (review branch,
    or PRs the agent found with its own provider tool)."""
    out: list[Classification] = []
    for f in findings:
        det = f["determination"]
        cid = f["check_id"]
        base: dict[str, Any] = {
            "check_id": cid,
            "label": f["label"],
            "determination": det,
            "kind": f["kind"],
            "evidence": f["evidence"],
        }
        if det == "verified_pass":
            continue
        if det in _SECTION:
            out.append(_section(base, f))
            continue
        # "pending" is a failure Hangar's own open PR already covers; "fail" is a confirmed one.
        if det == "pending" or cid in covered or f.get("open_pr_url"):
            ref = covered.get(cid) or f.get("open_pr_url")
            out.append(
                Classification(
                    **base,
                    cls=Cls.covered_by_pr,
                    reason=f"Already covered by an open pull request: {ref}.",
                    pr_url=ref,
                    next_action=f"Review and merge {ref}; {_verify_hint(cid)}.",
                )
            )
            continue
        if evidence is Evidence.stale:
            out.append(
                Classification(
                    **base,
                    cls=Cls.blocked_missing_evidence,
                    reason="Hangar's evidence does not describe the current default branch, so "
                    "the failure may already be fixed or may have changed.",
                    next_action="Refresh the evidence (operator: sync the repository, or grant "
                    "the token 'verify'), then start again.",
                )
            )
            continue
        plan = plans.get(cid) or {}
        native = (plan.get("provider_constraints") or {}).get("native_kind", f["kind"])
        handoff = plan.get("handoff") or {}
        if native in OPERATOR_KINDS:
            link = handoff.get("deep_link_url")
            out.append(
                Classification(
                    **base,
                    cls=Cls.requires_maintainer,
                    reason=str(handoff.get("reason") or "A provider setting, not a file."),
                    deep_link_url=link,
                    next_action=(
                        f"Maintainer: change the setting{f' at {link}' if link else ''} (no file "
                        f"change can satisfy it); {_verify_hint(cid)}."
                    ),
                )
            )
        elif cid in ALWAYS_MAINTAINER:
            out.append(
                Classification(
                    **base,
                    cls=Cls.requires_maintainer,
                    reason="Choosing a licence is the maintainer's decision; the workflow never "
                    "picks one.",
                    next_action=f"Maintainer: choose and add a licence; {_verify_hint(cid)}.",
                )
            )
        elif cid in DECISION_NEEDED:
            out.append(
                Classification(
                    **base,
                    cls=Cls.requires_maintainer,
                    reason="Needs an ownership or security-contact decision. The workflow never "
                    "invents owners or contacts; it may fix this only when the repository "
                    "already states them (declare the evidence paths).",
                    claimable_with_evidence=True,
                    next_action="Maintainer: name the owners/contact, or point the agent at the "
                    "file that already states them.",
                )
            )
        elif native == "report":
            out.append(
                Classification(
                    **base,
                    cls=Cls.requires_maintainer,
                    reason="Hangar has no template for this check. The agent may fix it beyond "
                    "Hangar's templates only with repository evidence (declare evidence paths, "
                    "e.g. the workflow file and the manifest declaring the test command).",
                    claimable_with_evidence=True,
                    next_action="Agent: declare a fix with evidence paths if the repository "
                    "shows the safe change; otherwise maintainer: decide.",
                )
            )
        else:
            out.append(
                Classification(
                    **base,
                    cls=Cls.locally_fixable,
                    reason=str(handoff.get("reason") or "A content change in the repository."),
                    next_action="Agent: declare, change, commit and validate on the review branch.",
                )
            )
    return out


def _section(base: dict[str, Any], f: Mapping[str, Any]) -> Classification:
    det = f["determination"]
    cid = f["check_id"]
    if det == "unknown":
        why = f.get("unknown_reason") or "undeterminable"
        action = (
            "Operator: grant the connection the permission Hangar needs to read this check."
            if why == "missing_permission"
            else "Operator: Hangar cannot decide this check; investigate before claiming it."
        )
        return Classification(
            **base, cls=Cls.unknown, reason=f"Hangar cannot decide it ({why}).", next_action=action
        )
    if det == "suppressed":
        return Classification(
            **base,
            cls=Cls.suppressed,
            reason="The repository opts out of this check in .hangar.json; it is not scored. The "
            "workflow never adds, removes or edits suppressions.",
            untrusted_note=f.get("untrusted_suppression_reason"),
            next_action="Maintainer: keep or remove the suppression deliberately.",
        )
    if det == "working":
        return Classification(
            **base,
            cls=Cls.working,
            reason="Hangar is submitting a correction right now.",
            next_action="Wait, then start again.",
        )
    return Classification(
        **base,
        cls=Cls.remediated,
        reason="Hangar recorded a fix that no provider read has confirmed.",
        next_action=f"Confirm it with a fresh Hangar read (`hangar_verify_fix`, check_ids=['{cid}']).",
    )
