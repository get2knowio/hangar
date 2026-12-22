"""Review finding 3 (spec 018): an applicability override changes findings without a sync, so the
agent ``evaluation_id`` — the digest of everything a finding derives from — must change with it.
Otherwise a fix plan issued before the override passes the stale-evaluation guard after it."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from hangar.domain.models import ApplicabilityOverride, Determination, Repo
from hangar.domain.policy import default_policy, determination
from hangar.services.agent_findings import evaluation_id
from tests.applicability_helpers import ALL_FACTS


def _ctx(repo: Repo) -> SimpleNamespace:
    return SimpleNamespace(repo=repo, remediations={}, policy=default_policy(), pr_urls={})


def _override(decision: str) -> ApplicabilityOverride:
    return ApplicabilityOverride(
        decision=decision, reason="ops said so", by="ops", at=datetime(2026, 12, 1, tzinfo=UTC)
    )


def test_the_evaluation_id_moves_when_an_override_flips_a_finding() -> None:
    repo = Repo(
        id="api",
        connection_id="gh-a",
        fails=["pinned_deps"],
        evaluated=["pinned_deps"],
        traits=ALL_FACTS,
        last_evaluated_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    excluded = repo.model_copy(
        update={"applicability_overrides": {"pinned_deps": _override("not_applicable")}}
    )
    assert determination(repo, "pinned_deps")[0] is Determination.fail
    assert determination(excluded, "pinned_deps")[0] is Determination.not_applicable

    plain, overridden = evaluation_id(_ctx(repo)), evaluation_id(_ctx(excluded))
    assert plain != overridden
    # The decision is part of it, not only the key: flipping not_applicable → applies moves it.
    applies = excluded.model_copy(
        update={"applicability_overrides": {"pinned_deps": _override("applies")}}
    )
    assert evaluation_id(_ctx(applies)) not in (plain, overridden)
    # Deterministic: the same state gives the same id.
    assert evaluation_id(_ctx(excluded)) == overridden
