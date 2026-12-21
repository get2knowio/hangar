"""Spec 004 — determinations, unknown reasons and the score breakdown.

Regression tests for #204 (a check no detector evaluated fabricated a pass), for the
all-suppressed repo scoring 100 and the empty fleet scoring 0, and for evidence that blamed
"insufficient scope" for every unknown.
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
    RemediationTier,
    Repo,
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

ALL = [c.id for c in all_checks()]


def _repo(**kw) -> Repo:
    kw.setdefault("evaluated", list(ALL))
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
