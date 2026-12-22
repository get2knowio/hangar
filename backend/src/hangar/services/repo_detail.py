"""Repo drill-down presenter (FR-005a, Story 3; prototype ``buildCtl`` + ``prList``).

Produces the RepoDetail contract: header, activity strip (CI, alerts, and — for
credential-less demo connections only — the prototype's illustrative PR list) and grouped
policy checks each carrying its resolved remediation control (structured kind, action
labels, evidence, open-PR overlay).
"""

from __future__ import annotations

from datetime import UTC, datetime

from hangar.domain.applicability import applicability_json, decide, traits_json
from hangar.domain.checks import GROUPS, all_checks
from hangar.domain.models import (
    Determination,
    FindingStatus,
    Policy,
    ProviderConnection,
    RemediationKind,
    RemediationState,
    RemediationTier,
    Repo,
    Tone,
    kind_for_tier,
    status_for,
    tier_label,
)
from hangar.domain.policy import (
    CheckOutcome,
    RemediationMap,
    awaiting_evaluation,
    breakdown_from,
    evidence_for,
    outcome,
    repo_accepted_beyond_policy,
    repo_preview_checks,
    repo_scored_checks,
)
from hangar.persistence.models import RemediationRow
from hangar.providers.base import provider_name
from hangar.services.freshness import repo_freshness
from hangar.services.sync import is_stale

_DEP_TITLES = [
    "actions/checkout to v4.2",
    "vite to 5.4.8",
    "fastapi to 0.115",
    "pydantic to 2.9",
    "ruff to 0.6.9",
]
_HUMAN_TITLES = [
    "Refactor poller cadence",
    "Add /health endpoint",
    "Fix webhook retry backoff",
    "Docs: homelab deploy guide",
]


def _relative_age(iso: str | None) -> str:
    """Compact age ("3d"/"5h"/"12m") from an ISO timestamp; "" when absent/unparseable."""
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return ""
    secs = int((datetime.now(UTC) - dt).total_seconds())
    if secs < 3600:
        return f"{max(secs // 60, 0)}m"
    if secs < 86400:
        return f"{secs // 3600}h"
    return f"{secs // 86400}d"


def _pr_list(repo: Repo, *, synthesize: bool) -> list[dict]:
    """Per-PR rows for the activity strip.

    Prefers the real open PRs the poller captured into the snapshot. For a credential-less
    demo connection with no captured PRs we keep the prototype's illustrative list so the
    offline demo renders as designed; for a live connection with none we return no rows
    (honest state) — the header still shows the true open-PR count.
    """
    if repo.pull_requests:
        return [
            {
                "title": pr.title,
                "kind": pr.kind,
                "status": "draft" if pr.draft else "open",
                "status_tone": (Tone.warn if pr.draft else Tone.neutral).value,
                "age": _relative_age(pr.created_at),
                "url": pr.url,
            }
            for pr in repo.pull_requests
        ]
    if not synthesize:
        return []
    prs: list[dict] = []
    for i in range(repo.bot_prs):
        cooldown = i == 0
        prs.append(
            {
                "title": f"Bump {_DEP_TITLES[i % len(_DEP_TITLES)]}",
                "kind": "dependabot",
                "status": "cooldown 4d" if cooldown else "ready",
                "status_tone": (Tone.warn if cooldown else Tone.passing).value,
                "age": f"{i + 1}d",
            }
        )
    for i in range(max(0, repo.open_prs - repo.bot_prs)):
        prs.append(
            {
                "title": _HUMAN_TITLES[i % len(_HUMAN_TITLES)],
                "kind": "human",
                "status": "in review",
                "status_tone": Tone.neutral.value,
                "age": f"{i + 2}d",
            }
        )
    return prs


def _alerts(repo: Repo) -> list[dict]:
    a = repo.alerts
    out = []
    if a.critical:
        out.append({"severity": "critical", "count": a.critical})
    if a.high:
        out.append({"severity": "high", "count": a.high})
    if a.moderate:
        out.append({"severity": "moderate", "count": a.moderate})
    if a.low:
        out.append({"severity": "low", "count": a.low})
    return out


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return (dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)).isoformat()


# States that a "Check with provider" can act on (spec 009). Demo: only an open simulated PR.
_RECONCILABLE_LIVE = frozenset(
    {
        RemediationState.pr_open,
        RemediationState.merged,
        RemediationState.pr_closed,
        RemediationState.applied,
        RemediationState.verified,
    }
)


def remediation_record(
    row: RemediationRow, *, is_demo: bool, current: Determination | None
) -> dict:
    """The structured remediation record for one check (spec 009 FR-015).

    Merge evidence and verification are reported separately and verbatim from the row;
    ``drifted`` is derived here: a fix verified earlier whose check fails in the current
    snapshot. Nothing here ever turns into a pass — the finding's determination does that.
    """
    try:
        state = RemediationState(row.state)
    except ValueError:
        state = None
    merge = None
    if row.pr_state is not None or row.pr_checked_at is not None:
        merge = {
            "state": row.pr_state,
            "merged_at": _iso(row.merged_at),
            "merge_commit_sha": row.merge_commit_sha,
            "checked_at": _iso(row.pr_checked_at),
        }
    verification = None
    if row.verification is not None:
        verification = {
            "status": row.verification,
            "verified_at": _iso(row.verified_at),
            "revision": row.verified_revision,
        }
    simulated = bool(row.simulated) or is_demo
    if is_demo:
        can_reconcile = state is RemediationState.pr_open
    else:
        can_reconcile = state in _RECONCILABLE_LIVE and (
            row.kind != RemediationKind.config_pr.value or row.pr_number is not None
        )
    return {
        "state": state.value if state else None,
        "kind": row.kind,
        "simulated": simulated,
        "pr_url": row.pr_url,
        "pr_number": row.pr_number,
        "branch": row.branch,
        "merge": merge,
        "applied_at": _iso(row.applied_at),
        "readback": row.readback,
        "verification": verification,
        "reconcile_error": row.reconcile_error,
        "drifted": state is RemediationState.verified and current is Determination.fail,
        "can_reconcile": can_reconcile,
    }


def build_repo_detail(
    repo: Repo,
    connection: ProviderConnection,
    policy: Policy,
    remediations: RemediationMap,
    rem_pr_urls: dict[tuple[str, str, str], str | None],
    rem_pr_numbers: dict[tuple[str, str, str], int | None],
    records: dict[str, RemediationRow] | None = None,
) -> dict:
    # Scored checks (the policy's enabled ones plus any preview check this repo accepted) and
    # the repo's remaining preview checks: shown, labelled, never scored (issue #263).
    scored_ids = {c.id for c in repo_scored_checks(repo, policy)}
    preview_ids = {c.id for c in repo_preview_checks(repo, policy)}
    accepted_here = set(repo_accepted_beyond_policy(repo, policy))
    checks = [c for c in all_checks() if c.id in scored_ids or c.id in preview_ids]
    read_only = not connection.writes

    groups = []
    dets: list[CheckOutcome] = []
    preview_dets: list[CheckOutcome] = []
    for g in GROUPS:
        group_checks = []
        for c in (x for x in checks if x.group == g):
            o = outcome(repo, c.id, remediations)
            det, reason = o.det, o.reason
            scored = c.id in scored_ids
            (dets if scored else preview_dets).append(o)
            status = status_for(det)
            tier = c.tier_for(connection.granted_capabilities)
            row = (records or {}).get(c.id)
            record = (
                remediation_record(row, is_demo=connection.is_demo, current=det)
                if row is not None
                else None
            )
            primary, secondary = _actions(
                status,
                tier,
                connection.provider_type,
                simulated=connection.is_demo,
                can_reconcile=bool(record and record["can_reconcile"]),
            )
            key = (repo.connection_id, repo.id, c.id)
            pending = status is FindingStatus.pending
            group_checks.append(
                {
                    "id": c.id,
                    "label": c.label,
                    "status": status.value,
                    # What the status rests on (verified pass vs a recorded-but-unverified fix,
                    # and why an unknown is unknown) — structured, never parsed from evidence.
                    "determination": det.value,
                    "unknown_reason": reason.value if reason else None,
                    # Structured remediation kind the client sends back — the UI must not
                    # reverse-engineer it from the action label (Constitution VII).
                    "kind": kind_for_tier(tier).value,
                    "tier_label": tier_label(tier),
                    "evidence": evidence_for(repo, c.id, det, reason),
                    "suppressed_reason": repo.suppressions.get(c.id)
                    if status is FindingStatus.suppressed
                    else None,
                    "open_pr_url": rem_pr_urls.get(key) if pending else None,
                    "open_pr_number": rem_pr_numbers.get(key) if pending else None,
                    "primary_action": primary,
                    "secondary_action": secondary,
                    "remediation": record,
                    # Issue #263: where the check stands in the policy, whether it counts in
                    # this repo's score, and at which scope a preview check was accepted.
                    "policy_state": policy.state(c.id).value,
                    "scored": scored,
                    "accepted_scope": "repo" if c.id in accepted_here else None,
                    "introduced_in": c.introduced_in,
                    # Spec 018: whether the check applies to this repo, the rule in words, the
                    # facts behind the decision and its source (derived / operator / universal).
                    "applicability": applicability_json(decide(repo, c)),
                }
            )
        if group_checks:
            groups.append({"group": g, "checks": group_checks})

    # Same breakdown function the overview and scorecard use, so the three figures agree.
    score = breakdown_from(
        dets,
        stale=is_stale(repo.last_evaluated_at),
        awaiting_evaluation=awaiting_evaluation(repo),
        preview=preview_dets,
        repo_accepted=repo_accepted_beyond_policy(repo, policy),
    )
    suppressed_count = score.suppressed

    ci = repo.ci_status.value
    return {
        "id": repo.id,
        "connection_label": connection.label,
        "description": repo.description,
        "read_only": read_only,
        "hygiene_pct": score.score_pct,
        "score": score.model_dump(mode="json"),
        "last_evaluated_at": repo.last_evaluated_at.isoformat() if repo.last_evaluated_at else None,
        # Spec 006: last observation, last attempt and the error that attempt hit, if any.
        "freshness": repo_freshness(repo),
        # Display only; logic reads ``score``.
        "pass_count": f"{score.numerator}/{score.denominator} scored"
        + (f" · {suppressed_count} suppressed" if suppressed_count else "")
        + (f" · {score.not_applicable} not applicable" if score.not_applicable else ""),
        "suppressed_count": suppressed_count,
        "open_prs": repo.open_prs,
        "ci": ci,
        "pull_requests": _pr_list(repo, synthesize=not connection.has_credential),
        "alerts": _alerts(repo),
        "check_groups": groups,
        # Spec 018: every repository fact recorded at the last sync, with its evidence.
        "traits": traits_json(repo),
    }


RECONCILE_LABEL = "Check with provider"
SIMULATED_MERGE_LABEL = "Mark merged (simulated)"


def _actions(
    status: FindingStatus,
    tier: RemediationTier,
    provider_type: str,
    *,
    simulated: bool = False,
    can_reconcile: bool = False,
) -> tuple[str | None, str | None]:
    """Resolve primary/secondary action labels (display only; the UI reads ``kind`` and
    ``remediation.can_reconcile``). A live open PR is reconciled with the provider; only a
    demo connection offers the simulated merge (spec 009)."""
    # A suppressed or not-applicable check opts out of scoring — it offers no remediation.
    if status in (
        FindingStatus.passing,
        FindingStatus.working,
        FindingStatus.suppressed,
        FindingStatus.not_applicable,
    ):
        return None, None
    if status is FindingStatus.pending:
        return None, SIMULATED_MERGE_LABEL if simulated else RECONCILE_LABEL
    secondary = RECONCILE_LABEL if can_reconcile and not simulated else None
    # fail / unknown
    if tier is RemediationTier.report:
        return None, secondary
    if tier is RemediationTier.link:
        return f"Open in {provider_name(provider_type)} ↗", secondary
    if tier is RemediationTier.patch:
        return "Enable", secondary
    if tier is RemediationTier.pr:
        return "Open fix PR", secondary
    return None, secondary  # defensive default for any future tier not handled above
