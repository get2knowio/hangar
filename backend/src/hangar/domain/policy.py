"""Policy construction + the evaluation engine (FR-005–FR-007, FR-019).

This is the provider-neutral scoring core. It mirrors the prototype's ``buildPolicy``,
``effStatus``, ``hygiene`` and roll-up logic so the shipped scorecard matches
``docs/prototype/Hangar.dc.html``. Remediation state overlays the raw finding: an
in-flight correction shows ``working``; an open Hangar PR shows ``pending``; a merged/
applied correction shows ``pass`` with the determination ``remediated`` (FR-005a).

Every figure is explainable (spec 004): :func:`determination` says what each finding rests
on, :func:`breakdown_from` turns a repo's determinations into numerator, denominator and
coverage, and :func:`fleet_score` averages only measured repos. See ``docs/scoring.md``.

Check applicability (spec 018): a check that does not apply to a repository — by its catalog
rule over the repository's recorded facts, or by an operator override — is ``not_applicable``
there: in neither the numerator nor the denominator, never a pass. A check whose applicability
cannot be determined stays applicable and ``unknown``. See :mod:`hangar.domain.applicability`.

Catalog versions and preview (issue #263): a catalog check the stored policy has no entry for
is in **preview** — evaluated and shown, but in neither the numerator nor the denominator.
:func:`accept_into_policy` and a repo's ``accepted_checks`` are the only ways a preview check
starts counting, and both are operator actions (Constitution II).
"""

from __future__ import annotations

from typing import NamedTuple

from hangar.domain.applicability import AWAITING_REEVALUATION, decide_for, derive_for
from hangar.domain.checks import BASELINE_CATALOG_VERSION, CATALOG, CATALOG_VERSION, all_checks
from hangar.domain.models import (
    Applicability,
    ApplicabilityDecision,
    ApplicabilitySource,
    Check,
    CheckState,
    Determination,
    FindingStatus,
    OverrideEffect,
    Policy,
    PolicyEntry,
    RemediationState,
    Repo,
    RepoTrait,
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


def new_entry(check: Check, *, enabled: bool = True) -> PolicyEntry:
    """A policy entry for ``check`` with its target seeded from the check's default."""
    return PolicyEntry(
        check_id=check.id,
        enabled=enabled,
        params={"target": check.default_target} if check.default_target is not None else {},
    )


def default_policy(catalog_version: int = BASELINE_CATALOG_VERSION) -> Policy:
    """A new install's policy: the checks of ``catalog_version`` enabled (prototype ``buildPolicy``).

    Only checks introduced at or before that version get an entry; every later check has none
    and so starts in ``preview`` — a fresh install scores exactly what an upgraded one does
    (issue #263). The default is :data:`BASELINE_CATALOG_VERSION`, not the running catalog's.
    """
    entries = [new_entry(c) for c in all_checks() if c.introduced_in <= catalog_version]
    return Policy(
        id="default", name="Fleet baseline", entries=entries, catalog_version=catalog_version
    )


def enabled_checks(policy: Policy) -> list[Check]:
    """The checks the policy SCORES for every repo (preview and disabled checks excluded)."""
    return [c for c in all_checks() if policy.is_enabled(c.id)]


def preview_checks(policy: Policy) -> list[Check]:
    """Catalog checks in preview under ``policy``: no entry, so evaluated and shown, not scored."""
    return [c for c in all_checks() if policy.state(c.id) is CheckState.preview]


def repo_scored_checks(repo: Repo, policy: Policy) -> list[Check]:
    """The checks ``repo`` is scored on: the policy's enabled checks plus any preview check the
    repo accepted into its own score (issue #263), in catalog order."""
    accepted = set(repo.accepted_checks)
    return [
        c
        for c in all_checks()
        if policy.is_enabled(c.id)
        or (c.id in accepted and policy.state(c.id) is CheckState.preview)
    ]


def repo_preview_checks(repo: Repo, policy: Policy) -> list[Check]:
    """Preview checks shown for ``repo`` but not scored for it (it has not accepted them)."""
    accepted = set(repo.accepted_checks)
    return [c for c in preview_checks(policy) if c.id not in accepted]


def repo_accepted_beyond_policy(repo: Repo, policy: Policy) -> list[str]:
    """Preview check ids this repo scores that the policy does not — the repo's difference from
    the install baseline, named in its breakdown."""
    accepted = set(repo.accepted_checks)
    return [c.id for c in preview_checks(policy) if c.id in accepted]


def reviewed_catalog_version(policy: Policy) -> int:
    """The highest catalog version every one of whose checks has a policy entry (0 if none)."""
    reviewed = 0
    for version in range(1, CATALOG_VERSION + 1):
        if any(policy.entry(c.id) is None for c in all_checks() if c.introduced_in == version):
            break
        reviewed = version
    return reviewed


def advance_catalog_version(policy: Policy) -> None:
    """Move the policy's recorded catalog version forward when its entries now cover a newer
    version. Never moves it back: a version, once reviewed, stays reviewed."""
    policy.catalog_version = max(policy.catalog_version, reviewed_catalog_version(policy))


class NotInPreview(ValueError):
    """Accepting a check that is not in preview under the policy (or is not a catalog check)."""

    def __init__(self, check_id: str, state: str) -> None:
        super().__init__(f"check '{check_id}' is {state}, not in preview")
        self.check_id = check_id
        self.state = state


def accept_into_policy(policy: Policy, check_ids: list[str]) -> list[str]:
    """Accept preview checks into ``policy``'s score (an operator action, Constitution II).

    Every id must be a catalog check in preview under the policy, or nothing changes
    (:class:`NotInPreview`). Returns the ids accepted, in catalog order, and moves the policy's
    catalog version forward when the acceptance completes a version.
    """
    wanted = set(check_ids)
    for cid in check_ids:
        if cid not in CATALOG:
            raise NotInPreview(cid, "not a catalog check")
        state = policy.state(cid)
        if state is not CheckState.preview:
            raise NotInPreview(cid, state.value)
    accepted = [c for c in all_checks() if c.id in wanted]
    policy.entries.extend(new_entry(c) for c in accepted)
    advance_catalog_version(policy)
    return [c.id for c in accepted]


def scored_checks(repo: Repo, policy: Policy) -> list[Check]:
    """Scored checks that this repo actually participates in — its suppressions removed.

    This is the score *denominator* for the repo: a check opted out via ``.hangar.json`` is
    neither counted as a pass nor a fail. Single-sourced so hygiene/pass_count and the
    scorecard roll-up agree.
    """
    return [c for c in repo_scored_checks(repo, policy) if c.id not in repo.suppressions]


def determination(
    repo: Repo, check_id: str, remediations: RemediationMap | None = None
) -> tuple[Determination, UnknownReason | None]:
    """What a finding rests on, and why it is unknown when it is (FR-002, FR-006).

    Order: a ``.hangar.json`` suppression wins over everything; then applicability (an operator
    override, else the check's rule over the repository's facts — spec 018): a check that does
    not apply is ``not_applicable``, and one whose applicability is undetermined is ``unknown``
    (the detector's own unknown reason when it reported one, else ``applicability_undetermined``)
    — its pass or fail may rest on something the repository does not have, so neither is used;
    then the remediation overlay; then the snapshot's recorded fail/unknown; then a pass — but
    ONLY when the provider's detector evaluated the check. A check no detector reported is
    ``unknown`` / ``not_evaluated``, never a pass by omission (#204, Constitution VIII). Under
    an operator *applies* override, a pass whose subject the facts say is absent or could not
    be read is withheld (:func:`_override_pass_withheld`).
    """
    if check_id in repo.suppressions:
        return Determination.suppressed, None
    applicability = decide_for(repo, check_id)
    if applicability.decision is ApplicabilityDecision.not_applicable:
        return Determination.not_applicable, None
    if _override_without_subject(repo, check_id, applicability):
        return Determination.unknown, UnknownReason.override_without_subject
    if applicability.decision is ApplicabilityDecision.undetermined:
        if check_id in repo.unknowns and check_id not in repo.fails:
            return Determination.unknown, repo.unknown_reasons.get(
                check_id, UnknownReason.undeterminable
            )
        if repo.evaluated is not None and check_id not in repo.evaluated:
            return Determination.unknown, UnknownReason.not_evaluated
        return Determination.unknown, UnknownReason.applicability_undetermined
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
        withheld = _override_pass_withheld(repo, check_id, applicability)
        if withheld is not None:
            return Determination.unknown, withheld
        return Determination.verified_pass, None
    return Determination.unknown, UnknownReason.not_evaluated


def _override_without_subject(repo: Repo, check_id: str, applicability: Applicability) -> bool:
    """An *applies* override on a repository where the check's feature does not exist
    (``OverrideEffect.no_subject``, e.g. private vulnerability reporting on a private
    repository): whatever the detector recorded, there is nothing the check could inspect or a
    fix could change, so the finding is ``override_without_subject`` (spec 018)."""
    rule = applicability.rule
    if (
        applicability.source is not ApplicabilitySource.operator
        or rule is None
        or rule.override_effect is not OverrideEffect.no_subject
    ):
        return False
    return derive_for(repo, check_id).decision is ApplicabilityDecision.not_applicable


def _override_pass_withheld(
    repo: Repo, check_id: str, applicability: Applicability
) -> UnknownReason | None:
    """Why a pass that rests only on an *applies* override is not a pass (spec 018).

    The override decides that the check counts; it does not supply what the check inspects. When
    the repository's facts say the subject is absent (``no``) a detector that found nothing to
    fail found nothing at all, and when they are undetermined the read that would have shown it
    did not happen — either way the pass is vacuous, so the finding is ``unknown``
    (``override_without_subject`` / ``applicability_undetermined``), never a ``verified_pass``
    (Constitution VIII). A recorded fail or detector unknown is evidence and stands.

    A rule whose facts only *scope* the check (``OverrideEffect.evaluate`` — e.g. a paid add-on
    on a private repository) withholds nothing: the subject the check inspects is still there,
    so under an *applies* override the detector's own result stands, as on any repository.
    """
    if applicability.source is not ApplicabilitySource.operator:
        return None
    rule = applicability.rule
    if rule is not None and rule.override_effect is OverrideEffect.evaluate:
        return None
    derived = derive_for(repo, check_id).decision
    if derived is ApplicabilityDecision.not_applicable:
        return UnknownReason.override_without_subject
    if derived is ApplicabilityDecision.undetermined:
        return UnknownReason.applicability_undetermined
    return None


def effective_status(
    repo: Repo, check_id: str, remediations: RemediationMap | None = None
) -> FindingStatus:
    """Display status incl. remediation overlay (prototype ``effStatus``), from the determination."""
    return status_for(determination(repo, check_id, remediations)[0])


class CheckOutcome(NamedTuple):
    """One check's determination for one repo, with what the breakdown needs to name it."""

    check_id: str
    det: Determination
    reason: UnknownReason | None = None
    # Whether an operator override decided the check's applicability (spec 018).
    overridden: bool = False


def outcome(repo: Repo, check_id: str, remediations: RemediationMap | None = None) -> CheckOutcome:
    """:func:`determination` for one check, as a :class:`CheckOutcome`."""
    det, reason = determination(repo, check_id, remediations)
    overridden = (
        check_id not in repo.suppressions
        and decide_for(repo, check_id).source is ApplicabilitySource.operator
    )
    return CheckOutcome(check_id, det, reason, overridden)


def breakdown_from(
    determinations: list[CheckOutcome],
    *,
    stale: bool = False,
    awaiting_evaluation: bool = False,
    preview: list[CheckOutcome] | None = None,
    repo_accepted: list[str] | None = None,
) -> ScoreBreakdown:
    """The score breakdown for one repo from its scored checks' determinations (FR-007/8).

    numerator = verified passes + remediated; denominator = enabled − suppressed −
    not_applicable; unknowns stay in the denominator. A repo is *measured* only when at least
    one scored check holds a determination — otherwise its score is ``None`` with a reason,
    never 100 or 0.

    ``preview`` are the determinations of the repo's preview checks (issue #263): counted
    separately (``preview`` / ``preview_fail``; one that does not apply counts in
    ``preview_not_applicable`` instead) and in neither the numerator nor the denominator.
    ``repo_accepted`` names the preview checks this repo accepted into its score.
    """
    b = ScoreBreakdown(enabled=len(determinations), stale=stale)
    pv = preview or []
    b.preview_not_applicable = sum(1 for o in pv if o.det is Determination.not_applicable)
    b.preview = len(pv) - b.preview_not_applicable
    b.preview_fail = sum(1 for o in pv if o.det is Determination.fail)
    b.repo_accepted = list(repo_accepted or [])
    b.applicability_overrides = [o.check_id for o in determinations if o.overridden] + [
        o.check_id for o in pv if o.overridden
    ]
    by_reason: dict[str, int] = {}
    for o in determinations:
        det, reason = o.det, o.reason
        if det is Determination.suppressed:
            b.suppressed += 1
        elif det is Determination.not_applicable:
            b.not_applicable += 1
            b.not_applicable_ids.append(o.check_id)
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
    b.denominator = b.enabled - b.suppressed - b.not_applicable
    b.numerator = b.verified_pass + b.remediated
    if b.enabled == 0:
        b.unmeasured_reason = UnmeasuredReason.no_enabled_checks
        return b
    if b.denominator == 0:
        b.unmeasured_reason = (
            UnmeasuredReason.none_applicable
            if b.not_applicable
            else UnmeasuredReason.all_suppressed
        )
        return b
    determined = b.denominator - b.unknown
    b.coverage_pct = round(determined / b.denominator * 100)
    if determined == 0:
        b.unmeasured_reason = UnmeasuredReason.nothing_determined
        return b
    if awaiting_evaluation:
        # A legacy snapshot (``evaluated`` is NULL, or no repository facts recorded — spec
        # 018): only its fails/unknowns are known, or which checks apply is not, so a
        # percentage would misstate it. Counts and coverage stay; the figure waits a sync.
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
        [outcome(repo, c.id, remediations) for c in repo_scored_checks(repo, policy)],
        stale=stale,
        awaiting_evaluation=awaiting_evaluation(repo),
        preview=[outcome(repo, c.id, remediations) for c in repo_preview_checks(repo, policy)],
        repo_accepted=repo_accepted_beyond_policy(repo, policy),
    )


def awaiting_evaluation(repo: Repo) -> bool:
    """A snapshot whose figure waits for the next sync: it was stored before the detector
    recorded what it evaluated (#204), before repository facts were recorded (spec 018), or
    before a fact a later catalog added was recorded (``public``, catalog v3).

    A fact ABSENT from the stored dict was never observed — the snapshot predates it — which
    is not the same as a fact recorded as undetermined (the read happened and could not say):
    the latter is a measured unknown, the former waits for the sync that records it, rather
    than lowering the figure on checks nobody has yet decided apply."""
    if repo.evaluated is None or repo.traits is None:
        return True
    return any(trait not in repo.traits for trait in RepoTrait)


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
    UnknownReason.applicability_undetermined: (
        "Whether this check applies to the repository could not be determined"
    ),
    UnknownReason.override_without_subject: (
        "An operator override says this check applies, but the repository has nothing for it "
        "to inspect"
    ),
}
_AWAITING_REEVALUATION = AWAITING_REEVALUATION


def evidence_for(
    repo: Repo,
    check_id: str,
    det: Determination,
    reason: UnknownReason | None = None,
) -> str:
    """Human evidence string for a finding, by determination and unknown reason (FR-004).

    A finding evaluated only because an operator override says the check applies names the
    override, so a result that rests on it is never mistaken for a derived one (spec 018)."""
    text = _evidence(repo, check_id, det, reason)
    if det not in (Determination.suppressed, Determination.not_applicable):
        app = decide_for(repo, check_id)
        if app.source is ApplicabilitySource.operator and app.override is not None:
            text = f"{text} · applies by operator override: {app.override.reason}"
    return text


def _evidence(
    repo: Repo,
    check_id: str,
    det: Determination,
    reason: UnknownReason | None = None,
) -> str:
    if det is Determination.suppressed:
        return repo.suppressions.get(check_id) or "Suppressed by .hangar.json"
    if det is Determination.not_applicable:
        # The rule, the facts it rests on and their evidence, or the override's reason.
        return decide_for(repo, check_id).evidence
    if det is Determination.unknown and reason in (
        UnknownReason.applicability_undetermined,
        UnknownReason.override_without_subject,
    ):
        # The facts the rule rests on (an applies override's reason is appended by
        # :func:`evidence_for`): what is missing or unreadable is the reason there is no result.
        return derive_for(repo, check_id).evidence
    detail = repo.check_details.get(check_id)
    if det is Determination.unknown:
        r = reason or UnknownReason.undeterminable
        if r is UnknownReason.not_evaluated and repo.evaluated is None:
            return _AWAITING_REEVALUATION
        if r is UnknownReason.undeterminable and detail:
            return detail  # what the detector could not decide, specific to this repo
        return _UNKNOWN_EVIDENCE[r]
    check = CATALOG.get(check_id)
    if det is Determination.fail:
        if detail:
            return detail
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
    if detail:
        return detail
    if check and check.evidence_pass:
        return check.evidence_pass
    return "Detected"
