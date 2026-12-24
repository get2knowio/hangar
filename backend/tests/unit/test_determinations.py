"""Spec 004 — determinations, unknown reasons and the score breakdown.

Regression tests for #204 (a check no detector evaluated fabricated a pass), for the
all-suppressed repo scoring 100 and the empty fleet scoring 0, and for evidence that blamed
"insufficient scope" for every unknown.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from hangar.domain.checks import CATALOG, all_checks
from hangar.domain.models import (
    ApplicabilityOverride,
    Check,
    Determination,
    FindingStatus,
    OverrideEffect,
    Policy,
    PolicyEntry,
    RemediationState,
    RemediationTier,
    Repo,
    RepoTrait,
    UnknownReason,
    UnmeasuredReason,
)
from hangar.domain.policy import (
    FilteredRemediationMap,
    default_policy,
    determination,
    effective_status,
    evidence_for,
    fleet_score,
    hygiene,
    pass_count,
    score_breakdown,
)
from tests.applicability_helpers import ALL_FACTS, all_facts

ALL = [c.id for c in all_checks()]


def _repo(**kw) -> Repo:
    kw.setdefault("evaluated", list(ALL))
    kw.setdefault("traits", ALL_FACTS)  # every catalog check applies (spec 018)
    return Repo(id="r1", connection_id="c1", **kw)


# ------------------------------------------------------------------ #204: no pass by omission
def test_check_not_evaluated_is_unknown_not_pass() -> None:
    repo = _repo(evaluated=[c for c in ALL if c != "license"])
    assert determination(repo, "license") == (Determination.unknown, UnknownReason.not_evaluated)
    assert effective_status(repo, "license") is FindingStatus.unknown


def test_data_only_catalog_check_renders_unknown_and_does_not_raise_score(monkeypatch) -> None:
    """SC-005 / #204: a check added purely as catalog data (no adapter detects it) shows
    `unknown`/`not_evaluated` — never a pass — and lowers coverage instead of inflating the
    score."""
    new = Check(
        id="brand_new_rule",
        label="Brand new rule",
        group="Security",
        tier=RemediationTier.report,
        evidence_fail="x",
    )
    import hangar.domain.checks as checks_mod
    import hangar.domain.policy as policy_mod

    catalog = {**CATALOG, new.id: new}
    ordered = [*all_checks(), new]
    monkeypatch.setattr(checks_mod, "CATALOG", catalog)
    monkeypatch.setattr(policy_mod, "CATALOG", catalog)
    monkeypatch.setattr(policy_mod, "all_checks", lambda: ordered)

    policy = default_policy()
    assert policy.is_enabled(new.id)  # introduced in the baseline version (1)
    scored = [c.id for c in ordered if policy.is_enabled(c.id)]
    repo = _repo()  # an adapter that evaluated today's catalog, not the new rule
    assert determination(repo, new.id) == (Determination.unknown, UnknownReason.not_evaluated)
    b = score_breakdown(repo, policy)
    assert b.denominator == len(scored)
    assert b.numerator == len(scored) - 1  # the new rule is not counted as a pass
    assert b.unknown_by_reason == {"not_evaluated": 1}
    assert b.score_pct == round((len(scored) - 1) / len(scored) * 100)


def test_legacy_snapshot_without_evaluated_set_awaits_reevaluation() -> None:
    repo = _repo(
        evaluated=None,
        fails=["license"],
        unknowns=["two_fa"],
        unknown_reasons={"two_fa": UnknownReason.missing_permission},
    )
    assert determination(repo, "license")[0] is Determination.fail
    assert determination(repo, "two_fa") == (
        Determination.unknown,
        UnknownReason.missing_permission,
    )
    det, reason = determination(repo, "readme")
    assert (det, reason) == (Determination.unknown, UnknownReason.not_evaluated)
    assert evidence_for(repo, "readme", det, reason) == "Awaiting re-evaluation on the next sync"
    # Scoring it from its one recorded fail would read ~0%: it is not measured until a sync.
    b = score_breakdown(repo, default_policy())
    assert (b.measured, b.score_pct) == (False, None)
    assert b.unmeasured_reason is UnmeasuredReason.awaiting_evaluation
    assert b.fail == 1 and b.coverage_pct is not None and b.coverage_pct < 10


# ------------------------------------------------------------------ reasons and evidence
def test_evidence_follows_the_unknown_reason() -> None:
    repo = _repo(unknowns=["two_fa"])
    u = Determination.unknown
    assert evidence_for(repo, "two_fa", u, UnknownReason.missing_permission) == (
        "Insufficient scope on this connection"
    )
    assert evidence_for(repo, "two_fa", u, UnknownReason.unavailable) == (
        "Not available on this provider"
    )
    assert "determined" in evidence_for(repo, "two_fa", u, UnknownReason.undeterminable)
    assert "no detector" in evidence_for(repo, "two_fa", u, UnknownReason.not_evaluated)
    # "Insufficient scope" is reserved for missing permission.
    for r in (UnknownReason.unavailable, UnknownReason.undeterminable, UnknownReason.not_evaluated):
        assert "scope" not in evidence_for(repo, "two_fa", u, r).lower()


def test_unknown_without_recorded_reason_reads_undeterminable() -> None:
    repo = _repo(unknowns=["two_fa"])
    assert determination(repo, "two_fa") == (Determination.unknown, UnknownReason.undeterminable)


def test_dep_review_pass_evidence_points_at_the_dependency_graph_check() -> None:
    """A `dep_review` pass is workflow presence only; its evidence must not imply the graph
    the action needs is on, and names the check that does read it (#110)."""
    repo = _repo()
    text = evidence_for(repo, "dep_review", Determination.verified_pass)
    assert "dependency graph" in text and "separate" in text
    assert CATALOG["dependency_graph"].label in text
    assert CATALOG["dep_review"].label == "Dependency review workflow present"


def test_dependency_graph_evidence_says_what_was_read() -> None:
    repo = _repo(fails=["dependency_graph"])
    fail = evidence_for(repo, "dependency_graph", Determination.fail)
    assert "disabled" in fail and "dependency review cannot run" in fail
    passed = evidence_for(_repo(), "dependency_graph", Determination.verified_pass)
    assert "dependency graph answered" in passed.lower()


# ------------------------------------------------------------------ determinations
def test_fail_wins_over_unknown_and_suppression_wins_over_everything() -> None:
    repo = _repo(fails=["license"], unknowns=["license"])
    assert determination(repo, "license")[0] is Determination.fail
    key = ("c1", "r1", "license")
    sup = _repo(fails=["license"], suppressions={"license": "why"})
    for state in RemediationState:
        assert determination(sup, "license", {key: state})[0] is Determination.suppressed


def test_overlay_is_pending_working_or_remediated_never_verified() -> None:
    repo = _repo(fails=["license"])
    key = ("c1", "r1", "license")
    assert determination(repo, "license", {key: RemediationState.pr_open})[0] is (
        Determination.pending
    )
    assert determination(repo, "license", {key: RemediationState.working})[0] is (
        Determination.working
    )
    det = determination(repo, "license", FilteredRemediationMap({key: RemediationState.fixed}))[0]
    assert det is Determination.remediated  # counted, but distinct from a verified pass
    assert effective_status(
        repo, "license", FilteredRemediationMap({key: RemediationState.fixed})
    ) is (FindingStatus.passing)
    assert "Simulated" in evidence_for(repo, "license", det)


def test_provider_evidence_states_never_overlay_a_pass() -> None:
    """Spec 009: merge evidence, a settings read-back, a closed PR and even a recorded
    verification add NO overlay — the snapshot alone decides the determination."""
    repo = _repo(fails=["license"])
    key = ("c1", "r1", "license")
    for state in (
        RemediationState.merged,
        RemediationState.applied,
        RemediationState.pr_closed,
        RemediationState.verified,
        RemediationState.deep_link,
    ):
        det = determination(repo, "license", {key: state})[0]
        assert det is Determination.fail, state
        assert effective_status(repo, "license", {key: state}) is FindingStatus.fail


# ------------------------------------------------------------------ breakdown + not measured
def test_breakdown_hand_calculated() -> None:
    """Spec US2 AS-1: 33 enabled, 3 suppressed, 20 verified + 1 remediated, 4 fail,
    1 pending, 4 unknown → 21 ÷ 30 = 70%, coverage 26/30 = 87%. (The spec's example had 32
    enabled and 2 suppressed; `dependency_graph` (#110) is the third suppression here so the
    hand calculation is unchanged.)"""
    fails = ["license", "readme", "templates", "contributing", "codeowners", "security_md"]
    unknowns = ["two_fa", "code_scanning", "secret_scanning", "workflow_permissions"]
    repo = _repo(
        fails=fails,
        unknowns=unknowns,
        unknown_reasons={u: UnknownReason.missing_permission for u in unknowns},
        suppressions={"sbom": "", "signed_releases": "internal", "dependency_graph": ""},
    )
    rem = FilteredRemediationMap(
        {
            ("c1", "r1", "license"): RemediationState.fixed,
            ("c1", "r1", "readme"): RemediationState.pr_open,
        }
    )
    b = score_breakdown(repo, default_policy(), rem)
    assert (b.enabled, b.suppressed, b.denominator) == (33, 3, 30)
    assert (b.verified_pass, b.remediated, b.pending, b.fail, b.unknown) == (20, 1, 1, 4, 4)
    assert (b.numerator, b.score_pct, b.coverage_pct, b.measured) == (21, 70, 87, True)
    assert b.unknown_by_reason == {"missing_permission": 4}
    assert hygiene(repo, default_policy(), rem) == 70
    assert pass_count(repo, default_policy(), rem) == 21


def test_all_suppressed_repo_is_not_measured_not_100() -> None:
    repo = _repo(suppressions={c: "" for c in ALL})
    b = score_breakdown(repo, default_policy())
    assert b.score_pct is None and not b.measured
    assert b.unmeasured_reason is UnmeasuredReason.all_suppressed
    assert b.coverage_pct is None


def test_nothing_determined_is_not_measured_not_0() -> None:
    repo = _repo(unknowns=list(ALL))
    b = score_breakdown(repo, default_policy())
    assert b.score_pct is None
    assert b.unmeasured_reason is UnmeasuredReason.nothing_determined
    assert b.coverage_pct == 0


def test_no_enabled_checks_is_not_measured() -> None:
    policy = Policy(entries=[PolicyEntry(check_id=c, enabled=False) for c in ALL])
    b = score_breakdown(_repo(), policy)
    assert b.unmeasured_reason is UnmeasuredReason.no_enabled_checks and b.score_pct is None


def test_fleet_mean_excludes_unmeasured_and_empty_fleet_has_no_figure() -> None:
    policy = default_policy()
    measured = score_breakdown(_repo(fails=["license"]), policy)  # 31/32 → 97
    unmeasured = score_breakdown(_repo(suppressions={c: "" for c in ALL}), policy)
    assert fleet_score([measured, unmeasured]) == (97, None, 1)
    assert fleet_score([]) == (None, UnmeasuredReason.no_repos, 0)
    assert fleet_score([unmeasured]) == (None, UnmeasuredReason.no_measured_repos, 0)


# ------------------------------------------------------------------ spec 018: applicability
def _no(*facts: str) -> dict:
    return all_facts(True, **dict.fromkeys(facts, False))


def _undetermined(*facts: str) -> dict:
    return all_facts(True, **dict.fromkeys(facts, None))


def _override(decision: str, reason: str = "Operator said so") -> ApplicabilityOverride:
    return ApplicabilityOverride(
        decision=decision, reason=reason, by="ops", at=datetime(2026, 12, 1, tzinfo=UTC)
    )


def test_not_applicable_is_never_a_pass_even_when_the_detector_passed_vacuously() -> None:
    repo = _repo(traits=_no("has_dockerfile"))  # pinned_deps evaluated, not failing: "pass"
    assert determination(repo, "pinned_deps") == (Determination.not_applicable, None)
    assert effective_status(repo, "pinned_deps") is FindingStatus.not_applicable
    assert "Does not apply" in evidence_for(repo, "pinned_deps", Determination.not_applicable)


def test_not_applicable_is_never_remediated_or_pending_whatever_the_overlay_says() -> None:
    repo = _repo(fails=["pinned_deps"], traits=_no("has_dockerfile"))
    key = ("c1", "r1", "pinned_deps")
    for state in (RemediationState.fixed, RemediationState.pr_open, RemediationState.working):
        overlay = FilteredRemediationMap({key: state})
        assert determination(repo, "pinned_deps", overlay)[0] is Determination.not_applicable
        assert effective_status(repo, "pinned_deps", overlay) is FindingStatus.not_applicable


def test_a_not_applicable_check_leaves_numerator_and_denominator() -> None:
    """33 enabled; no Dockerfile, no workflows (pinned_deps, actions_pinned_sha,
    dangerous_workflow do not apply — all three "passed"); license fails; signed_releases
    suppressed → 29 ÷ 29 … minus the fail: 28 ÷ 29 = 96.55 → 97."""
    repo = _repo(
        fails=["license"],
        suppressions={"signed_releases": ""},
        traits=_no("has_dockerfile", "has_workflows"),
    )
    b = score_breakdown(repo, default_policy())
    assert (b.enabled, b.suppressed, b.not_applicable) == (33, 1, 3)
    assert b.denominator == b.enabled - b.suppressed - b.not_applicable == 29
    assert (b.numerator, b.verified_pass, b.fail) == (28, 28, 1)
    assert b.score_pct == 97
    # Catalog order, not rule order.
    order = [c.id for c in all_checks()]
    assert b.not_applicable_ids == sorted(
        ["pinned_deps", "actions_pinned_sha", "dangerous_workflow"], key=order.index
    )
    assert b.applicability_overrides == []
    assert pass_count(repo, default_policy()) == 28


def test_a_suppression_wins_over_not_applicable() -> None:
    repo = _repo(suppressions={"pinned_deps": "no"}, traits=_no("has_dockerfile"))
    assert determination(repo, "pinned_deps")[0] is Determination.suppressed
    b = score_breakdown(repo, default_policy())
    assert (b.suppressed, b.not_applicable) == (1, 0)


def test_every_check_excluded_with_one_not_applicable_is_none_applicable() -> None:
    policy = Policy(
        entries=[PolicyEntry(check_id=c, enabled=c in ("pinned_deps", "license")) for c in ALL]
    )
    repo = _repo(suppressions={"license": ""}, traits=_no("has_dockerfile"))
    b = score_breakdown(repo, policy)
    assert (b.denominator, b.score_pct, b.measured) == (0, None, False)
    assert b.unmeasured_reason is UnmeasuredReason.none_applicable
    # Only suppressions: still all_suppressed.
    only_suppressed = _repo(suppressions={"license": "", "pinned_deps": ""}, traits=ALL_FACTS)
    assert (
        score_breakdown(only_suppressed, policy).unmeasured_reason
        is UnmeasuredReason.all_suppressed
    )


def test_a_preview_check_that_does_not_apply_is_counted_apart() -> None:
    # pinned_deps has no policy entry → preview (issue #263).
    policy = Policy(entries=[PolicyEntry(check_id=c) for c in ALL if c != "pinned_deps"])
    repo = _repo(fails=["pinned_deps"], traits=_no("has_dockerfile"))
    b = score_breakdown(repo, policy)
    assert (b.preview_not_applicable, b.preview, b.preview_fail) == (1, 0, 0)
    assert b.not_applicable == 0 and b.enabled == len(ALL) - 1
    applies = score_breakdown(_repo(fails=["pinned_deps"], traits=ALL_FACTS), policy)
    assert (applies.preview_not_applicable, applies.preview, applies.preview_fail) == (0, 1, 1)


# --- undetermined facts (US2)
def test_undetermined_keeps_the_detectors_own_unknown_reason() -> None:
    repo = _repo(
        unknowns=["two_fa"],
        unknown_reasons={"two_fa": UnknownReason.unavailable},
        traits=_undetermined("org_owned"),
    )
    assert determination(repo, "two_fa") == (Determination.unknown, UnknownReason.unavailable)


def test_undetermined_turns_a_detector_fail_or_pass_into_unknown() -> None:
    for fails in ([], ["pinned_deps"]):
        repo = _repo(fails=fails, traits=_undetermined("has_dockerfile"))
        assert determination(repo, "pinned_deps") == (
            Determination.unknown,
            UnknownReason.applicability_undetermined,
        )
        assert effective_status(repo, "pinned_deps") is FindingStatus.unknown
        b = score_breakdown(repo, default_policy())
        assert b.not_applicable == 0 and b.denominator == 33  # stays in the denominator
        assert b.unknown_by_reason == {"applicability_undetermined": 1}
    text = evidence_for(
        _repo(traits=_undetermined("has_dockerfile")),
        "pinned_deps",
        Determination.unknown,
        UnknownReason.applicability_undetermined,
    )
    assert "could not be determined" in text and "Dockerfile" in text


def test_undetermined_and_not_evaluated_is_not_evaluated() -> None:
    repo = _repo(
        evaluated=[c for c in ALL if c != "pinned_deps"], traits=_undetermined("has_dockerfile")
    )
    assert determination(repo, "pinned_deps") == (
        Determination.unknown,
        UnknownReason.not_evaluated,
    )


def test_undetermined_is_never_higher_than_known() -> None:
    """SC-003 in the small: losing the fact never raises the score."""
    known = score_breakdown(_repo(traits=ALL_FACTS), default_policy())
    lost = score_breakdown(_repo(traits=_undetermined("has_dockerfile")), default_policy())
    assert lost.score_pct is not None and known.score_pct is not None
    assert lost.score_pct <= known.score_pct


def test_a_snapshot_without_facts_awaits_evaluation() -> None:
    b = score_breakdown(_repo(traits=None), default_policy())
    assert b.score_pct is None and not b.measured
    assert b.unmeasured_reason is UnmeasuredReason.awaiting_evaluation


def test_a_snapshot_stored_before_a_fact_existed_awaits_evaluation() -> None:
    """A live snapshot stored before catalog v3 has facts but no ``public`` key: the fact was
    never observed, so the figure waits for the sync that records it rather than dropping on
    checks nobody has yet decided apply (review of #296: 100 → 94)."""
    pre_v3 = {k: v for k, v in ALL_FACTS.items() if k is not RepoTrait.public}
    b = score_breakdown(_repo(traits=pre_v3), default_policy())
    assert b.score_pct is None and not b.measured
    assert b.unmeasured_reason is UnmeasuredReason.awaiting_evaluation
    # Recorded as undetermined (the read happened and could not say) is a measured unknown.
    recorded = score_breakdown(_repo(traits=_undetermined("public")), default_policy())
    assert recorded.measured and recorded.score_pct is not None
    assert score_breakdown(_repo(traits=ALL_FACTS), default_policy()).score_pct == 100


# --- operator overrides (US4)
def test_override_applies_where_the_fact_is_no_keeps_a_detector_fail() -> None:
    repo = _repo(
        fails=["pinned_deps"],
        traits=_no("has_dockerfile"),
        applicability_overrides={"pinned_deps": _override("applies", "Dockerfile under docker/")},
    )
    assert determination(repo, "pinned_deps") == (Determination.fail, None)
    text = evidence_for(repo, "pinned_deps", Determination.fail)
    assert "operator override" in text and "Dockerfile under docker/" in text


def test_override_applies_never_makes_a_pass_of_a_subject_the_facts_say_is_absent() -> None:
    """Constitution VIII: the override decides the check counts; it cannot supply a Dockerfile.
    A detector that found nothing to fail in a repository without one found nothing at all."""
    repo = _repo(
        traits=_no("has_dockerfile"),
        applicability_overrides={"pinned_deps": _override("applies", "Dockerfile under docker/")},
    )
    assert determination(repo, "pinned_deps") == (
        Determination.unknown,
        UnknownReason.override_without_subject,
    )
    text = evidence_for(
        repo, "pinned_deps", Determination.unknown, UnknownReason.override_without_subject
    )
    assert "has_dockerfile=False" in text and "Dockerfile under docker/" in text
    b = score_breakdown(repo, default_policy())
    assert b.unknown_by_reason == {"override_without_subject": 1}
    assert (
        b.numerator
        == score_breakdown(_repo(traits=_no("has_dockerfile")), default_policy()).numerator
    )  # the override did not add a pass


def test_override_applies_never_makes_a_pass_of_an_unread_subject() -> None:
    """Review finding 1: refused Dockerfile / latest-release reads + an applies override were
    verified passes (score 91% → 97%). Undetermined facts give no pass under an override."""
    traits = {**ALL_FACTS, **_undetermined("has_dockerfile", "publishes_releases")}
    repo = _repo(traits=traits)
    forced = repo.model_copy(
        update={
            "applicability_overrides": {
                "pinned_deps": _override("applies"),
                "release_health": _override("applies"),
            }
        }
    )
    for cid in ("pinned_deps", "release_health"):
        assert determination(forced, cid) == (
            Determination.unknown,
            UnknownReason.applicability_undetermined,
        ), cid
    before = score_breakdown(repo, default_policy())
    after = score_breakdown(forced, default_policy())
    assert (after.numerator, after.denominator, after.score_pct) == (
        before.numerator,
        before.denominator,
        before.score_pct,
    )
    # A recorded fail or detector unknown is evidence: under the override it stands.
    failing = forced.model_copy(update={"fails": ["pinned_deps"]})
    assert determination(failing, "pinned_deps") == (Determination.fail, None)
    refused = forced.model_copy(
        update={
            "unknowns": ["release_health"],
            "unknown_reasons": {"release_health": UnknownReason.missing_permission},
        }
    )
    assert determination(refused, "release_health") == (
        Determination.unknown,
        UnknownReason.missing_permission,
    )


def test_override_applies_passes_when_the_subject_is_there() -> None:
    repo = _repo(
        traits=ALL_FACTS,
        applicability_overrides={"pinned_deps": _override("applies")},
    )
    assert determination(repo, "pinned_deps") == (Determination.verified_pass, None)
    universal = _repo(
        traits=ALL_FACTS, applicability_overrides={"license": _override("not_applicable")}
    )
    assert determination(universal, "readme") == (Determination.verified_pass, None)


@pytest.mark.parametrize("check_id", ["secret_scanning", "dep_review"])
def test_a_private_repo_is_not_scored_on_a_paid_feature_by_default(check_id: str) -> None:
    """Catalog v3: on a private repository the feature is a paid add-on, so leaving it off is
    not a failure — the check is not applicable, a failed read or not."""
    failing = _repo(fails=[check_id], traits=_no("public"))
    assert determination(failing, check_id) == (Determination.not_applicable, None)
    public = _repo(fails=[check_id], traits=ALL_FACTS)
    assert determination(public, check_id) == (Determination.fail, None)
    undetermined = _repo(fails=[check_id], traits=_undetermined("public"))
    assert determination(undetermined, check_id) == (
        Determination.unknown,
        UnknownReason.applicability_undetermined,
    )


@pytest.mark.parametrize("check_id", ["secret_scanning", "dep_review"])
def test_an_applies_override_on_a_private_repo_evaluates_the_check_normally(check_id: str) -> None:
    """These rules only scope the check (``OverrideEffect.evaluate``): the feature is there to
    read on a private repository, so an operator who pays for it opts the repository in and gets
    the detector's own result — a pass is a pass, a fail a fail — never
    ``override_without_subject``."""
    assert CATALOG[check_id].applies_when.override_effect is OverrideEffect.evaluate
    opted_in = {check_id: _override("applies", "We pay for Advanced Security")}
    passing = _repo(traits=_no("public"), applicability_overrides=opted_in)
    assert determination(passing, check_id) == (Determination.verified_pass, None)
    failing = passing.model_copy(update={"fails": [check_id]})
    assert determination(failing, check_id) == (Determination.fail, None)
    # Visibility unread: the override still decides, and the detector's result still stands.
    unread = _repo(traits=_undetermined("public"), applicability_overrides=opted_in)
    assert determination(unread, check_id) == (Determination.verified_pass, None)
    # A detector unknown stays an unknown with its own reason.
    refused = passing.model_copy(
        update={
            "unknowns": [check_id],
            "unknown_reasons": {check_id: UnknownReason.missing_permission},
        }
    )
    assert determination(refused, check_id) == (
        Determination.unknown,
        UnknownReason.missing_permission,
    )


def test_an_applies_override_cannot_conjure_a_feature_a_private_repo_does_not_have() -> None:
    """Private vulnerability reporting does not exist on a private repository
    (``OverrideEffect.no_subject``): an applies override there is ``override_without_subject``
    whatever the detector recorded — never a permanent fail whose fix cannot run, nor a pass."""
    check_id = "private_vulnerability_reporting"
    assert CATALOG[check_id].applies_when.override_effect is OverrideEffect.no_subject
    opted_in = {check_id: _override("applies", "Opted in by mistake")}
    expected = (Determination.unknown, UnknownReason.override_without_subject)
    for recorded in (
        {},
        {"fails": [check_id]},
        {"unknowns": [check_id], "unknown_reasons": {check_id: UnknownReason.unavailable}},
    ):
        repo = _repo(traits=_no("public"), applicability_overrides=opted_in, **recorded)
        assert determination(repo, check_id) == expected, recorded
    # Public: the override changes nothing, the detector decides.
    public = _repo(fails=[check_id], traits=ALL_FACTS, applicability_overrides=opted_in)
    assert determination(public, check_id) == (Determination.fail, None)
    # Visibility unread: a fail stands, a pass is withheld until visibility is known.
    unread = _repo(traits=_undetermined("public"), applicability_overrides=opted_in)
    assert determination(unread, check_id) == (
        Determination.unknown,
        UnknownReason.applicability_undetermined,
    )
    unread_fail = unread.model_copy(update={"fails": [check_id]})
    assert determination(unread_fail, check_id) == (Determination.fail, None)


def test_a_subject_naming_rule_still_withholds_a_pass_on_a_private_repo() -> None:
    """The effect belongs to each check's rule: ``pinned_deps`` (spec 018's
    ``withhold_vacuous_pass``) on a private repository with no Dockerfile keeps
    ``override_without_subject`` — only the paid-feature rules relaxed."""
    assert CATALOG["pinned_deps"].applies_when.override_effect is (
        OverrideEffect.withhold_vacuous_pass
    )
    repo = _repo(
        traits=all_facts(True, has_dockerfile=False, public=False),
        applicability_overrides={"pinned_deps": _override("applies")},
    )
    assert determination(repo, "pinned_deps") == (
        Determination.unknown,
        UnknownReason.override_without_subject,
    )


def test_override_not_applicable_excludes_and_suppression_still_wins() -> None:
    repo = _repo(
        fails=["license"],
        traits=ALL_FACTS,
        applicability_overrides={"license": _override("not_applicable")},
    )
    assert determination(repo, "license")[0] is Determination.not_applicable
    suppressed = repo.model_copy(update={"suppressions": {"license": "opt out"}})
    assert determination(suppressed, "license")[0] is Determination.suppressed
    assert score_breakdown(suppressed, default_policy()).applicability_overrides == []


def test_the_breakdown_names_every_overridden_check_in_both_directions() -> None:
    repo = _repo(
        traits=_no("has_dockerfile"),
        applicability_overrides={
            "pinned_deps": _override("applies"),
            "readme": _override("not_applicable"),
        },
    )
    b = score_breakdown(repo, default_policy())
    order = [c.id for c in all_checks()]
    assert b.applicability_overrides == sorted(["pinned_deps", "readme"], key=order.index)
    assert b.not_applicable_ids == ["readme"]
