"""Hygiene scorecard aggregation (FR-005–FR-007; prototype ``scRows``/``scRollup``).

Builds the per-repo × per-check matrix, the fleet compliance roll-up, per-check fail
counts, group spans, and the top-drift chips. Failing-only dimming is applied to cells.
Each row carries its score breakdown (numerator ÷ denominator, coverage) so the figure is
explainable (spec 004).
"""

from __future__ import annotations

from hangar.domain.checks import GROUPS
from hangar.domain.models import (
    Determination,
    FindingStatus,
    Policy,
    ProviderConnection,
    Repo,
    ScoreBreakdown,
    status_for,
)
from hangar.domain.policy import (
    RemediationMap,
    awaiting_evaluation,
    breakdown_from,
    enabled_checks,
    fleet_score,
    outcome,
    preview_checks,
    repo_accepted_beyond_policy,
    repo_preview_checks,
)
from hangar.services.sync import is_stale


def _badge_before_colon(label: str) -> str:
    # The dense scorecard column shows the provider prefix ("gh"); the overview table,
    # which has more room, shows the org ("get2knowio"). This asymmetry is intentional
    # and matches the prototype — do not "unify" them.
    return label.split(":")[0]


def build_scorecard(
    repos: list[Repo],
    connections: dict[str, ProviderConnection],
    policy: Policy,
    remediations: RemediationMap,
    *,
    failing_only: bool = False,
) -> dict:
    checks = enabled_checks(policy)

    # Single O(repos × checks) pass: build the determination matrix once, then derive every
    # roll-up (breakdowns, compliance, clear, per-check counts, rows, top-drift) from it.
    matrix: dict[tuple[str, str], list[FindingStatus]] = {}
    breakdowns: dict[tuple[str, str], ScoreBreakdown] = {}
    for r in repos:
        key = (r.connection_id, r.id)
        dets = [outcome(r, c.id, remediations) for c in checks]
        matrix[key] = [status_for(o.det) for o in dets]
        # The matrix columns are the policy's scored checks; a repo that accepted a preview
        # check into its own score is scored on it too, and its breakdown names it (#263).
        accepted = repo_accepted_beyond_policy(r, policy)
        breakdowns[key] = breakdown_from(
            dets + [outcome(r, cid, remediations) for cid in accepted],
            stale=is_stale(r.last_evaluated_at),
            awaiting_evaluation=awaiting_evaluation(r),
            preview=[outcome(r, c.id, remediations) for c in repo_preview_checks(r, policy)],
            repo_accepted=accepted,
        )

    # Mean over MEASURED repos only; an empty fleet or one with nothing measured has no figure
    # (null + reason), never a misleading 0% or 100% (spec 004 FR-009).
    compliance, unmeasured, measured_count = fleet_score(list(breakdowns.values()))
    clear = sum(
        1
        for b in breakdowns.values()
        if b.measured and b.score_pct is not None and b.score_pct >= 85
    )

    groups = []
    for g in GROUPS:
        n = sum(1 for c in checks if c.group == g)
        if n:
            groups.append({"label": g, "span": n})

    check_meta = []
    rollup: list[dict[str, str | int]] = []
    for i, c in enumerate(checks):
        # fail_count is *failures only* — `unknown` (undeterminable), pending/working
        # (in-flight remediations) and not-applicable cells (spec 018) must not be conflated
        # with a fail (honest state).
        column = [matrix[(r.connection_id, r.id)][i] for r in repos]
        fails = sum(1 for st in column if st is FindingStatus.fail)
        n_a = sum(1 for st in column if st is FindingStatus.not_applicable)
        check_meta.append(
            {"id": c.id, "label": c.label, "fail_count": fails, "not_applicable_count": n_a}
        )
        if fails:
            label = c.label.lower().replace(" present", "").replace(" enabled", "")
            rollup.append({"label": label, "count": fails})
    rollup.sort(key=lambda x: int(x["count"]), reverse=True)
    rollup = rollup[:4]

    # Preview checks are evaluated and shown, never scored (#263): their failures are counted
    # here so they stay visible, apart from the scored columns and the top-drift roll-up.
    preview_meta = []
    for c in preview_checks(policy):
        pdets = [outcome(r, c.id, remediations).det for r in repos]
        preview_meta.append(
            {
                "id": c.id,
                "label": c.label,
                "fail_count": sum(1 for d in pdets if d is Determination.fail),
                "not_applicable_count": sum(1 for d in pdets if d is Determination.not_applicable),
            }
        )

    rows = []
    for r in repos:
        conn = connections.get(r.connection_id)
        key = (r.connection_id, r.id)
        rows.append(
            {
                "repo_id": r.id,
                "connection_id": r.connection_id,
                "hygiene_pct": breakdowns[key].score_pct,
                "score": breakdowns[key].model_dump(mode="json"),
                "connection_badge": _badge_before_colon(conn.label) if conn else r.connection_id,
                "cells": [s.value for s in matrix[key]],
            }
        )

    return {
        "compliance_pct": compliance,
        "compliance_unmeasured_reason": unmeasured.value if unmeasured else None,
        "measured_repo_count": measured_count,
        "clear_count": clear,
        "repo_count": len(repos),
        "failing_only": failing_only,
        "groups": groups,
        "checks": check_meta,
        "preview_checks": preview_meta,
        "rows": rows,
        "rollup": rollup,
    }
