"""Before/after score impact of a change to what a repository is scored on.

Shared by preview-check acceptance (issue #263) and applicability overrides (spec 018): the
dry run an operator sees before confirming either, computed with the same
:func:`~hangar.domain.policy.score_breakdown` every score surface uses, so the preview matches
the result by construction.
"""

from __future__ import annotations

from typing import Any

from hangar.domain.models import Policy, Repo, ScoreBreakdown
from hangar.domain.policy import RemediationMap, fleet_score, score_breakdown


def brief(b: ScoreBreakdown) -> dict[str, Any]:
    return {
        "score_pct": b.score_pct,
        "measured": b.measured,
        "numerator": b.numerator,
        "denominator": b.denominator,
    }


def repo_impact(
    before_repo: Repo,
    after_repo: Repo,
    before_policy: Policy,
    after_policy: Policy,
    remediations: RemediationMap,
    *,
    before_ids: list[str],
    after_ids: list[str],
    force: bool = False,
) -> dict[str, Any] | None:
    """One repo's before/after (contract ``RepoImpact``), or None when the set of checks it is
    scored on does not change (``before_ids`` / ``after_ids``, in catalog order) and ``force``
    is false."""
    if before_ids == after_ids and not force:
        return None
    b = score_breakdown(before_repo, before_policy, remediations)
    a = score_breakdown(after_repo, after_policy, remediations)
    delta = (
        a.score_pct - b.score_pct if a.score_pct is not None and b.score_pct is not None else None
    )
    return {
        "connection_id": before_repo.connection_id,
        "repo_id": before_repo.id,
        "added": [c for c in after_ids if c not in before_ids],
        "removed": [c for c in before_ids if c not in after_ids],
        "before": brief(b),
        "after": brief(a),
        "delta": delta,
        "score_changes": b.score_pct != a.score_pct or b.measured != a.measured,
    }


def sort_changes(changes: list[dict[str, Any]]) -> None:
    """Largest drops first; repos whose score cannot be compared (unmeasured) last."""
    changes.sort(
        key=lambda r: (r["delta"] is None, r["delta"] or 0, r["connection_id"], r["repo_id"])
    )


def fleet_figure(repos: list[Repo], policy: Policy, remediations: RemediationMap) -> dict:
    """The fleet figure (contract ``FleetFigure``) for ``repos`` under ``policy``."""
    pct, _reason, measured = fleet_score([score_breakdown(r, policy, remediations) for r in repos])
    return {"compliance_pct": pct, "measured_repo_count": measured}
