"""T021 — Check evaluation semantics: pass/fail/unknown, hygiene math, catalog shape."""

from __future__ import annotations

from hangar.domain.checks import CATALOG, GROUPS, all_checks
from hangar.domain.models import FindingStatus, RemediationState, Repo
from hangar.domain.policy import (
    FilteredRemediationMap,
    default_policy,
    effective_status,
    enabled_checks,
    hygiene,
)
from tests.applicability_helpers import ALL_FACTS


def _repo(fails=None, unknowns=None, suppressions=None) -> Repo:
    # A snapshot whose detector evaluated the whole catalog: a pass must be *evaluated*, never
    # implied by omission (#204) — see test_determinations.py for the not-evaluated cases.
    return Repo(
        id="r1",
        connection_id="c1",
        fails=fails or [],
        unknowns=unknowns or [],
        suppressions=suppressions or {},
        evaluated=[c.id for c in all_checks()],
        traits=ALL_FACTS,  # every catalog check applies (spec 018)
    )


def test_catalog_size_matches_registry_count() -> None:
    # Renamed from test_catalog_has_exactly_31_checks, which asserted 32 under a stale name
    # (spec 004). The README/docstring counts are tied to len(CATALOG) in
    # test_check_inventory.py.
    assert len(CATALOG) == 34
    assert len(all_checks()) == 34


def test_groups_are_five_and_cover_all_checks() -> None:
    assert len(GROUPS) == 5
    grouped = [c for c in all_checks()]
    assert {c.group for c in grouped} == set(GROUPS)
    # every catalog check belongs to one of the 5 groups
    assert all(c.group in GROUPS for c in CATALOG.values())


def test_effective_status_pass_fail_unknown() -> None:
    repo = _repo(fails=["license"], unknowns=["two_fa"])
    assert effective_status(repo, "license") is FindingStatus.fail
    assert effective_status(repo, "two_fa") is FindingStatus.unknown
    # a check neither failing nor unknown passes
    passing_check = next(c.id for c in all_checks() if c.id not in ("license", "two_fa"))
    assert effective_status(repo, passing_check) is FindingStatus.passing


def test_remediation_overlay_changes_status() -> None:
    repo = _repo(fails=["license"])
    key = (repo.connection_id, repo.id, "license")
    base = {key: RemediationState.working}
    assert effective_status(repo, "license", base) is FindingStatus.working

    pr_open = {key: RemediationState.pr_open}
    assert effective_status(repo, "license", pr_open) is FindingStatus.pending

    fixed = FilteredRemediationMap({key: RemediationState.fixed})
    assert effective_status(repo, "license", fixed) is FindingStatus.passing


def test_hygiene_rollup_math() -> None:
    policy = default_policy()
    total = len(enabled_checks(policy))
    # A new install scores the 33 checks of catalog version 1; readme_badges (v2) is preview.
    assert total == 33

    clean = _repo()
    assert hygiene(clean, policy) == 100

    one_fail = _repo(fails=["license"])
    expected = round((total - 1) / total * 100)
    assert hygiene(one_fail, policy) == expected

    # a fixed remediation restores that check to passing → back to 100
    fixed_map = FilteredRemediationMap(
        {(one_fail.connection_id, one_fail.id, "license"): RemediationState.fixed}
    )
    assert hygiene(one_fail, policy, fixed_map) == 100


def test_hygiene_unknown_counts_as_not_passing() -> None:
    policy = default_policy()
    total = len(enabled_checks(policy))
    repo = _repo(unknowns=["two_fa"])
    expected = round((total - 1) / total * 100)
    assert hygiene(repo, policy) == expected


def test_suppressed_wins_over_fail_pass_and_remediation() -> None:
    # A suppressed check reports `suppressed` regardless of the underlying fail/unknown or
    # any in-flight remediation overlay — the opt-out is absolute (honest state).
    repo = _repo(fails=["license"], suppressions={"license": "internal tool"})
    assert effective_status(repo, "license") is FindingStatus.suppressed

    key = (repo.connection_id, repo.id, "license")
    for state in (RemediationState.working, RemediationState.pr_open, RemediationState.fixed):
        assert effective_status(repo, "license", {key: state}) is FindingStatus.suppressed

    # A check that would otherwise pass, suppressed, still shows suppressed (not a free pass).
    passing = next(c.id for c in all_checks() if c.id != "license")
    repo2 = _repo(suppressions={passing: ""})
    assert effective_status(repo2, passing) is FindingStatus.suppressed


def test_suppressed_check_drops_out_of_the_denominator() -> None:
    policy = default_policy()
    total = len(enabled_checks(policy))

    # A failing-but-suppressed check no longer drags the score: denominator shrinks by one
    # and the remaining checks all pass → 100%.
    repo = _repo(fails=["license"], suppressions={"license": "no deps"})
    assert hygiene(repo, policy) == 100

    # A second, non-suppressed fail is scored against the reduced denominator.
    repo2 = _repo(fails=["license", "readme"], suppressions={"license": "no deps"})
    expected = round((total - 1 - 1) / (total - 1) * 100)
    assert hygiene(repo2, policy) == expected


def test_all_checks_suppressed_is_not_measured() -> None:
    # Regression (spec 004): this used to score 100, implying a measured, perfect result.
    policy = default_policy()
    repo = _repo(fails=["license"], suppressions={c.id: "" for c in all_checks()})
    # Empty scored set → no figure (None), never 100 and never a divide-by-zero.
    assert hygiene(repo, policy) is None


def test_an_unfiltered_fixed_never_becomes_a_pass() -> None:
    """Spec 009 defence in depth: only a loader-filtered overlay may carry a counting ``fixed``.
    A plain dict (a caller that skipped ``repositories.overlay_state``) leaves the provider's
    own determination in charge, so a failing check stays failing."""
    policy = default_policy()
    repo = _repo(fails=["license"])
    key = (repo.connection_id, repo.id, "license")
    raw = {key: RemediationState.fixed}
    assert effective_status(repo, "license", raw) is FindingStatus.fail
    assert hygiene(repo, policy, raw) == hygiene(repo, policy)
    assert effective_status(repo, "license", FilteredRemediationMap(raw)) is FindingStatus.passing
