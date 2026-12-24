"""Spec 018 — the applicability decision (``hangar.domain.applicability.decide``).

Pure over the domain: a check's rule (data) over a snapshot's facts, an operator override, and
the v1 rule set pinned by check id so a rule cannot widen or narrow silently.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from hangar.domain.applicability import (
    AWAITING_REEVALUATION,
    applicability_json,
    decide,
    decide_for,
    traits_json,
)
from hangar.domain.checks import CATALOG, all_checks
from hangar.domain.models import (
    TRAITS,
    ApplicabilityDecision,
    ApplicabilityOverride,
    ApplicabilitySource,
    Repo,
    RepoTrait,
    TraitObservation,
    UnknownReason,
)
from tests.applicability_helpers import all_facts

AT = datetime(2026, 12, 1, tzinfo=UTC)

# The v1 rule set (data-model.md): check id → (facts, any one of which makes it apply; text).
V1_RULES = {
    "pinned_deps": (["has_dockerfile"], "Repositories with a Dockerfile at the root"),
    "lockfile": (
        ["package_manifest"],
        "Repositories with a package.json, pyproject.toml, Cargo.toml, go.mod, Gemfile, "
        "composer.json or Pipfile",
    ),
    "actions_pinned_sha": (["has_workflows"], "Repositories with CI workflows"),
    "dangerous_workflow": (["has_workflows"], "Repositories with CI workflows"),
    "release_health": (["publishes_releases"], "Repositories that publish releases"),
    "signed_releases": (["publishes_releases"], "Repositories that publish releases"),
    "two_fa": (["org_owned"], "Repositories owned by an organization"),
}
# Catalog v3: public-only rules. Two are features paid for on private repositories, one exists
# only on public repositories.
_PAID = (
    "Public repositories (on a private one the feature is a paid add-on; opt a repository in "
    "with an applies override)"
)
V3_RULES = {
    "secret_scanning": (["public"], _PAID),
    "dep_review": (["public"], _PAID),
    "private_vulnerability_reporting": (
        ["public"],
        "Public repositories (the provider offers it on public repositories only)",
    ),
}
RULES = {**V1_RULES, **V3_RULES}


def _repo(traits=None, overrides=None) -> Repo:  # noqa: ANN001
    return Repo(
        id="r1",
        connection_id="c1",
        traits=traits,
        applicability_overrides=overrides or {},
    )


def _override(decision: str, reason: str = "Test fixture image") -> ApplicabilityOverride:
    return ApplicabilityOverride(decision=decision, reason=reason, by="ops@example", at=AT)


def test_the_rule_set_is_exactly_the_documented_one() -> None:
    declared = {
        c.id: ([t.value for t in c.applies_when.any_of], c.applies_when.description)
        for c in all_checks()
        if c.applies_when is not None
    }
    assert declared == RULES


def test_every_fact_has_a_label_and_a_description() -> None:
    assert set(TRAITS) == set(RepoTrait)
    for trait, info in TRAITS.items():
        assert info.label and info.description, trait


@pytest.mark.parametrize("check_id", sorted(RULES))
def test_a_rule_applies_when_its_fact_is_yes_and_not_when_no(check_id: str) -> None:
    (fact,) = RULES[check_id][0]
    check = CATALOG[check_id]
    yes = decide(_repo(all_facts(False, **{fact: True})), check)
    assert (yes.decision, yes.source) == (
        ApplicabilityDecision.applies,
        ApplicabilitySource.derived,
    )
    no = decide(_repo(all_facts(True, **{fact: False})), check)
    assert (no.decision, no.source) == (
        ApplicabilityDecision.not_applicable,
        ApplicabilitySource.derived,
    )
    assert no.reason is None
    # The evidence names the rule and the observed fact.
    assert RULES[check_id][1] in no.evidence
    assert TRAITS[RepoTrait(fact)].label in no.evidence
    assert f"test fixture: {fact}=False" in no.evidence


def test_any_one_yes_fact_is_enough() -> None:
    from hangar.domain.models import ApplicabilityRule, Check, RemediationTier

    check = Check(
        id="either",
        label="Either",
        group="Security",
        tier=RemediationTier.report,
        applies_when=ApplicabilityRule(
            any_of=[RepoTrait.has_dockerfile, RepoTrait.has_workflows], description="Either"
        ),
    )
    assert (
        decide(_repo(all_facts(False, has_workflows=True)), check).decision
        is ApplicabilityDecision.applies
    )
    # One yes outweighs an undetermined sibling; an undetermined one outweighs a no.
    assert (
        decide(_repo(all_facts(None, has_workflows=True)), check).decision
        is ApplicabilityDecision.applies
    )
    undetermined = decide(_repo(all_facts(False, has_dockerfile=None)), check)
    assert undetermined.decision is ApplicabilityDecision.undetermined
    assert undetermined.reason is UnknownReason.applicability_undetermined
    assert decide(_repo(all_facts(False)), check).decision is ApplicabilityDecision.not_applicable


def test_an_undetermined_fact_never_excludes_the_check() -> None:
    app = decide(_repo(all_facts(True, has_dockerfile=None)), CATALOG["pinned_deps"])
    assert app.decision is ApplicabilityDecision.undetermined
    assert app.reason is UnknownReason.applicability_undetermined
    assert "could not be determined" in app.evidence


def test_a_missing_fact_entry_is_undetermined_not_no() -> None:
    facts = all_facts(True)
    del facts[RepoTrait.org_owned]
    app = decide(_repo(facts), CATALOG["two_fa"])
    assert app.decision is ApplicabilityDecision.undetermined


def test_a_universal_check_applies_to_every_repository() -> None:
    for repo in (_repo(all_facts(False)), _repo(None)):
        app = decide(repo, CATALOG["license"])
        assert (app.decision, app.source, app.rule) == (
            ApplicabilityDecision.applies,
            ApplicabilitySource.universal,
            None,
        )


def test_a_legacy_snapshot_is_undetermined_awaiting_re_evaluation() -> None:
    app = decide(_repo(None), CATALOG["pinned_deps"])
    assert app.decision is ApplicabilityDecision.undetermined
    assert app.evidence == AWAITING_REEVALUATION
    facts = traits_json(_repo(None))
    assert [f["id"] for f in facts] == [t.value for t in RepoTrait]
    assert {(f["value"], f["evidence"]) for f in facts} == {(None, AWAITING_REEVALUATION)}


def test_an_override_wins_over_the_derived_decision_in_both_directions() -> None:
    applies = decide(
        _repo(all_facts(True, has_dockerfile=False), {"pinned_deps": _override("applies")}),
        CATALOG["pinned_deps"],
    )
    assert (applies.decision, applies.source) == (
        ApplicabilityDecision.applies,
        ApplicabilitySource.operator,
    )
    assert "Test fixture image" in applies.evidence and "ops@example" in applies.evidence
    excluded = decide(
        _repo(all_facts(True), {"pinned_deps": _override("not_applicable")}),
        CATALOG["pinned_deps"],
    )
    assert (excluded.decision, excluded.source) == (
        ApplicabilityDecision.not_applicable,
        ApplicabilitySource.operator,
    )
    # An override decides even on a legacy snapshot and on a universal check.
    assert (
        decide(_repo(None, {"license": _override("not_applicable")}), CATALOG["license"]).decision
        is ApplicabilityDecision.not_applicable
    )


def test_an_override_for_another_check_does_not_leak() -> None:
    repo = _repo(all_facts(False), {"lockfile": _override("applies")})
    assert decide(repo, CATALOG["pinned_deps"]).decision is ApplicabilityDecision.not_applicable
    assert decide(repo, CATALOG["lockfile"]).decision is ApplicabilityDecision.applies


def test_a_non_catalog_id_applies() -> None:
    assert decide_for(_repo(all_facts(False)), "not_a_check").decision is (
        ApplicabilityDecision.applies
    )


def test_the_contract_shape() -> None:
    app = decide(
        _repo(all_facts(True), {"two_fa": _override("not_applicable", "Personal repo")}),
        CATALOG["two_fa"],
    )
    shape = applicability_json(app)
    assert set(shape) == {"decision", "source", "evidence", "reason", "rule", "override"}
    assert shape["decision"] == "not_applicable" and shape["source"] == "operator"
    assert shape["rule"] == {
        "any_of": ["org_owned"],
        "description": "Repositories owned by an organization",
        "override_effect": "withhold_vacuous_pass",
    }
    assert shape["override"]["reason"] == "Personal repo"
    assert shape["override"]["at"].startswith("2026-12-01")


def test_trait_observations_carry_their_reason() -> None:
    facts = all_facts(True)
    facts[RepoTrait.org_owned] = TraitObservation(
        value=None, evidence="not reported", reason=UnknownReason.unavailable
    )
    by_id = {f["id"]: f for f in traits_json(_repo(facts))}
    assert by_id["org_owned"]["reason"] == "unavailable"
    assert by_id["has_dockerfile"] == {
        "id": "has_dockerfile",
        "label": TRAITS[RepoTrait.has_dockerfile].label,
        "description": TRAITS[RepoTrait.has_dockerfile].description,
        "value": True,
        "evidence": "test fixture: has_dockerfile=True",
        "reason": None,
    }
