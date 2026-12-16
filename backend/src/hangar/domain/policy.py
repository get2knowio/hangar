"""Policy construction + the evaluation engine (FR-005–FR-007, FR-019).

This is the provider-neutral scoring core. It mirrors the prototype's ``buildPolicy``,
``effStatus``, ``hygiene`` and roll-up logic so the shipped scorecard matches
``docs/prototype/Hangar.dc.html``. Remediation state overlays the raw finding: an
in-flight correction shows ``working``; an open Hangar PR shows ``pending``; a merged/
applied correction shows ``pass`` with the determination ``remediated`` (FR-005a).

Every figure is explainable (spec 004): :func:`determination` says what each finding rests
on, :func:`breakdown_from` turns a repo's determinations into numerator, denominator and
coverage, and :func:`fleet_score` averages only measured repos. See ``docs/scoring.md``.
"""

from __future__ import annotations

from hangar.domain.checks import CATALOG, all_checks
from hangar.domain.models import (
    Check,
    Determination,
    FindingStatus,
    Policy,
    PolicyEntry,
    RemediationState,
    Repo,
    ScoreBreakdown,
    Tone,
    UnknownReason,
    UnmeasuredReason,
    status_for,
)

# (connection_id, repo_id, check_id) -> RemediationState. Connection-scoped so a fix on
# one connection's repo never overlays a same-named repo under another connection.
RemediationMap = dict[tuple[str, str, str], RemediationState]


class FilteredRemediationMap(dict[tuple[str, str, str], RemediationState]):
    """A remediation overlay that ``repositories.overlay_state`` has already filtered.

    Only this type may carry a ``fixed`` that counts: the loaders build it after dropping
    every state but the in-flight ones and a DEMO connection's simulated fix. A plain dict
    handed to :func:`determination` — a future caller that skipped the loaders — never turns
    ``fixed`` into a pass, so the guarantee does not rest on every caller remembering
    (spec 009, Constitution VIII).
    """


def default_policy() -> Policy:
    """All catalog checks enabled; targets seeded from each check's default (prototype ``buildPolicy``)."""
    entries = [
        PolicyEntry(
            check_id=c.id,
            enabled=True,
            params={"target": c.default_target} if c.default_target is not None else {},
        )
        for c in all_checks()
    ]
    return Policy(id="default", name="Fleet baseline", entries=entries)


def enabled_checks(policy: Policy) -> list[Check]:
    return [c for c in all_checks() if policy.is_enabled(c.id)]


def scored_checks(repo: Repo, policy: Policy) -> list[Check]:
    """Enabled checks that this repo actually participates in — its suppressions removed.

    This is the score *denominator* for the repo: a check opted out via ``.hangar.json`` is
    neither counted as a pass nor a fail. Single-sourced so hygiene/pass_count and the
    scorecard roll-up agree.
    """
    return [c for c in enabled_checks(policy) if c.id not in repo.suppressions]


def determination(
    repo: Repo, check_id: str, remediations: RemediationMap | None = None
) -> tuple[Determination, UnknownReason | None]:
    """What a finding rests on, and why it is unknown when it is (FR-002, FR-006).

    Order: a ``.hangar.json`` suppression wins over everything; then the remediation overlay;
    then the snapshot's recorded fail/unknown; then a pass — but ONLY when the provider's
    detector evaluated the check. A check no detector reported is ``unknown`` /
    ``not_evaluated``, never a pass by omission (#204, Constitution VIII).
    """
    if check_id in repo.suppressions:
        return Determination.suppressed, None
    # The overlay holds in-flight states only, plus a demo connection's simulated ``fixed``
    # (``repositories.overlay_state`` decides). Any other remediation state — merged, closed,
    # applied, verified — leaves the provider's own determination in charge: on a live
    # connection a pass comes only from a fresh read (spec 009, Constitution VIII).
    rem = (remediations or {}).get((repo.connection_id, repo.id, check_id))
    if rem is RemediationState.fixed and isinstance(remediations, FilteredRemediationMap):
        return Determination.remediated, None
    if rem is RemediationState.working:
        return Determination.working, None
    if rem is RemediationState.pr_open:
        return Determination.pending, None
    if check_id in repo.fails:
        return Determination.fail, None
    if check_id in repo.unknowns:
        return Determination.unknown, repo.unknown_reasons.get(
            check_id, UnknownReason.undeterminable
        )
    if repo.evaluated is not None and check_id in repo.evaluated:
        return Determination.verified_pass, None
    return Determination.unknown, UnknownReason.not_evaluated


def effective_status(
    repo: Repo, check_id: str, remediations: RemediationMap | None = None
) -> FindingStatus:
    """Display status incl. remediation overlay (prototype ``effStatus``), from the determination."""
    return status_for(determination(repo, check_id, remediations)[0])


def breakdown_from(
    determinations: list[tuple[Determination, UnknownReason | None]],
    *,
    stale: bool = False,
    awaiting_evaluation: bool = False,
) -> ScoreBreakdown:
    """The score breakdown for one repo from its enabled checks' determinations (FR-007/8).

    numerator = verified passes + remediated; denominator = enabled − suppressed; unknowns
    stay in the denominator. A repo is *measured* only when at least one scored check holds a
    determination — otherwise its score is ``None`` with a reason, never 100 or 0.
    """
    b = ScoreBreakdown(enabled=len(determinations), stale=stale)
    by_reason: dict[str, int] = {}
    for det, reason in determinations:
        if det is Determination.suppressed:
            b.suppressed += 1
        elif det is Determination.verified_pass:
            b.verified_pass += 1
        elif det is Determination.remediated:
            b.remediated += 1
        elif det is Determination.pending:
            b.pending += 1
        elif det is Determination.working:
            b.working += 1
        elif det is Determination.fail:
            b.fail += 1
        else:
            b.unknown += 1
            key = (reason or UnknownReason.undeterminable).value
            by_reason[key] = by_reason.get(key, 0) + 1
    b.unknown_by_reason = dict(sorted(by_reason.items()))
    b.denominator = b.enabled - b.suppressed
    b.numerator = b.verified_pass + b.remediated
    if b.enabled == 0:
        b.unmeasured_reason = UnmeasuredReason.no_enabled_checks
        return b
    if b.denominator == 0:
        b.unmeasured_reason = UnmeasuredReason.all_suppressed
        return b
    determined = b.denominator - b.unknown
    b.coverage_pct = round(determined / b.denominator * 100)
    if determined == 0:
        b.unmeasured_reason = UnmeasuredReason.nothing_determined
        return b
    if awaiting_evaluation:
        # A legacy snapshot (``evaluated`` is NULL): only its fails/unknowns are known, so a
        # percentage would understate it. Counts and coverage stay; the figure waits a sync.
        b.unmeasured_reason = UnmeasuredReason.awaiting_evaluation
        return b
    b.measured = True
    b.score_pct = round(b.numerator / b.denominator * 100)
    return b


def score_breakdown(
    repo: Repo,
    policy: Policy,
    remediations: RemediationMap | None = None,
    *,
    stale: bool = False,
) -> ScoreBreakdown:
    return breakdown_from(
        [determination(repo, c.id, remediations) for c in enabled_checks(policy)],
        stale=stale,
        awaiting_evaluation=repo.evaluated is None,
    )


def fleet_score(
    breakdowns: list[ScoreBreakdown],
) -> tuple[int | None, UnmeasuredReason | None, int]:
    """Fleet compliance = mean of MEASURED repos' scores (FR-009).

    Returns ``(pct, unmeasured_reason, measured_count)``. An empty fleet or a fleet with no
    measured repo has no figure — ``None`` with a reason, never a misleading 0%.
    """
    scores = [b.score_pct for b in breakdowns if b.measured and b.score_pct is not None]
    if not breakdowns:
        return None, UnmeasuredReason.no_repos, 0
    if not scores:
        return None, UnmeasuredReason.no_measured_repos, 0
    return round(sum(scores) / len(scores)), None, len(scores)


def hygiene(repo: Repo, policy: Policy, remediations: RemediationMap | None = None) -> int | None:
    """Counted passes ÷ scored checks, as a percent; ``None`` when nothing was measured."""
    return score_breakdown(repo, policy, remediations).score_pct


def pass_count(repo: Repo, policy: Policy, remediations: RemediationMap | None = None) -> int:
    """The score numerator: verified passes + remediated fixes."""
    return score_breakdown(repo, policy, remediations).numerator


def hygiene_tone(pct: int | None) -> Tone:
    """Hygiene color thresholds (prototype ``hygColor``): ≥85 pass, ≥65 warn, else fail."""
    if pct is None:
        return Tone.unknown
    if pct >= 85:
        return Tone.passing
    if pct >= 65:
        return Tone.warn
    return Tone.fail


_UNKNOWN_EVIDENCE: dict[UnknownReason, str] = {
    UnknownReason.missing_permission: "Insufficient scope on this connection",
    UnknownReason.unavailable: "Not available on this provider",
    UnknownReason.undeterminable: "Could not be determined from the provider's response",
    UnknownReason.not_evaluated: "Not evaluated: no detector on this provider reports this check",
}
_AWAITING_REEVALUATION = "Awaiting re-evaluation on the next sync"


def evidence_for(
    repo: Repo,
    check_id: str,
    det: Determination,
    reason: UnknownReason | None = None,
) -> str:
    """Human evidence string for a finding, by determination and unknown reason (FR-004)."""
    if det is Determination.suppressed:
        return repo.suppressions.get(check_id) or "Suppressed by .hangar.json"
    if det is Determination.unknown:
        r = reason or UnknownReason.undeterminable
        if r is UnknownReason.not_evaluated and repo.evaluated is None:
            return _AWAITING_REEVALUATION
        return _UNKNOWN_EVIDENCE[r]
    check = CATALOG.get(check_id)
    if det is Determination.fail:
        return check.evidence_fail if check else "Not detected"
    if det is Determination.working:
        return "Submitting correction…"
    if det is Determination.pending:
        return "Correction opened as a pull request"
    if det is Determination.remediated:
        # Only a demo connection's simulated fix reaches here (spec 009): a live remediation
        # never overlays a pass, so this text never describes a real repository.
        return "Simulated fix on a demo connection; no provider was read"
    # verified pass. Enrich the license finding with the detected SPDX id (e.g. "MIT").
    if check_id == "license" and repo.license_spdx:
        return repo.license_spdx
    if check and check.evidence_pass:
        return check.evidence_pass
    return "Detected"
