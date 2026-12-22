"""Check applicability (spec 018): does a catalog check apply to this repository?

A catalog check may declare, as data, the repository facts it applies to
(``Check.applies_when``: any one named fact true). The adapters record each fact tri-state on
the snapshot (``Repo.traits``: yes / no / undetermined, with evidence). An operator may override
the decision per (connection, repository, check) with a reason. :func:`decide` combines them:

1. an operator override decides (source ``operator``);
2. a check with no rule applies to every repository (source ``universal``);
3. a rule applies when any named fact is *yes*; otherwise, when any named fact is
   *undetermined*, the decision is *undetermined* — the check stays applicable and ``unknown``
   (never silently excluded, never a pass); otherwise it does not apply (source ``derived``).

A snapshot recorded before facts existed (``traits is None``) is *undetermined* for every rule;
its score waits for the next sync (:func:`hangar.domain.policy.breakdown_from`). Pure over the
domain; every surface reaches it through :func:`hangar.domain.policy.determination`.
"""

from __future__ import annotations

from hangar.domain.checks import CATALOG
from hangar.domain.models import (
    TRAITS,
    Applicability,
    ApplicabilityDecision,
    ApplicabilitySource,
    Check,
    Repo,
    RepoTrait,
    TraitObservation,
    UnknownReason,
)

AWAITING_REEVALUATION = "Awaiting re-evaluation on the next sync"


def _fact_text(trait: RepoTrait, obs: TraitObservation | None) -> str:
    label = TRAITS[trait].label
    if obs is None:
        return f"{label}: not recorded at the last sync"
    if obs.value is None:
        return f"{label}: could not be determined — {obs.evidence}"
    return f"{label}: {'yes' if obs.value else 'no'} — {obs.evidence}"


def decide(repo: Repo, check: Check) -> Applicability:
    """Whether ``check`` applies to ``repo``, its source and the evidence for the decision."""
    rule = check.applies_when
    override = repo.applicability_overrides.get(check.id)
    if override is not None:
        if override.decision == "not_applicable":
            return Applicability(
                decision=ApplicabilityDecision.not_applicable,
                source=ApplicabilitySource.operator,
                evidence=f"Does not apply (operator override by {override.by}): {override.reason}",
                rule=rule,
                override=override,
            )
        return Applicability(
            decision=ApplicabilityDecision.applies,
            source=ApplicabilitySource.operator,
            evidence=f"Applies (operator override by {override.by}): {override.reason}",
            rule=rule,
            override=override,
        )
    return derive(repo, check)


def derive(repo: Repo, check: Check) -> Applicability:
    """What the repository's facts say about ``check``, ignoring any operator override.

    :func:`hangar.domain.policy.determination` asks this under an *applies* override: the
    override decides that the check counts, but it cannot supply the subject the check
    inspects — a pass resting on a fact that says *no* or *undetermined* is vacuous."""
    rule = check.applies_when
    if rule is None:
        return Applicability(
            decision=ApplicabilityDecision.applies,
            source=ApplicabilitySource.universal,
            evidence="Applies to every repository",
        )
    if repo.traits is None:
        return Applicability(
            decision=ApplicabilityDecision.undetermined,
            source=ApplicabilitySource.derived,
            evidence=AWAITING_REEVALUATION,
            reason=UnknownReason.applicability_undetermined,
            rule=rule,
        )
    observations = [(t, repo.traits.get(t)) for t in rule.any_of]
    yes = [(t, o) for t, o in observations if o is not None and o.value is True]
    if yes:
        return Applicability(
            decision=ApplicabilityDecision.applies,
            source=ApplicabilitySource.derived,
            evidence="; ".join(_fact_text(t, o) for t, o in yes),
            rule=rule,
        )
    undetermined = [(t, o) for t, o in observations if o is None or o.value is None]
    if undetermined:
        return Applicability(
            decision=ApplicabilityDecision.undetermined,
            source=ApplicabilitySource.derived,
            evidence=(
                "Whether this check applies could not be determined: "
                + "; ".join(_fact_text(t, o) for t, o in undetermined)
            ),
            reason=UnknownReason.applicability_undetermined,
            rule=rule,
        )
    return Applicability(
        decision=ApplicabilityDecision.not_applicable,
        source=ApplicabilitySource.derived,
        evidence=(
            f"Does not apply — the rule is “{rule.description}”. "
            + "; ".join(_fact_text(t, o) for t, o in observations)
        ),
        rule=rule,
    )


def decide_for(repo: Repo, check_id: str) -> Applicability:
    """:func:`decide` by check id; a non-catalog id applies (nothing to exclude it by)."""
    check = CATALOG.get(check_id)
    if check is None:
        return Applicability(
            decision=ApplicabilityDecision.applies,
            source=ApplicabilitySource.universal,
            evidence="Applies to every repository",
        )
    return decide(repo, check)


def derive_for(repo: Repo, check_id: str) -> Applicability:
    """:func:`derive` by check id; a non-catalog id applies (nothing to exclude it by)."""
    check = CATALOG.get(check_id)
    if check is None:
        return decide_for(repo, check_id)
    return derive(repo, check)


def applicability_json(app: Applicability) -> dict:
    """The contract's ``CheckApplicability`` shape for one (repo, check) decision."""
    return {
        "decision": app.decision.value,
        "source": app.source.value,
        "evidence": app.evidence,
        "reason": app.reason.value if app.reason is not None else None,
        "rule": app.rule.model_dump(mode="json") if app.rule is not None else None,
        "override": app.override.model_dump(mode="json") if app.override is not None else None,
    }


def traits_json(repo: Repo) -> list[dict]:
    """Every repository fact (contract ``TraitFact``), in vocabulary order, with its label and
    description from :data:`TRAITS` — a legacy snapshot lists each as not yet determined."""
    out = []
    for trait, info in TRAITS.items():
        obs = repo.traits.get(trait) if repo.traits is not None else None
        out.append(
            {
                "id": trait.value,
                "label": info.label,
                "description": info.description,
                "value": obs.value if obs is not None else None,
                "evidence": (
                    obs.evidence
                    if obs is not None
                    else (AWAITING_REEVALUATION if repo.traits is None else "Not recorded")
                ),
                "reason": (
                    obs.reason.value
                    if obs is not None and obs.reason is not None
                    else (None if obs is not None else UnknownReason.undeterminable.value)
                ),
            }
        )
    return out
