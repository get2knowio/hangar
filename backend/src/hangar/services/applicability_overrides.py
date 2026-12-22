"""Operator applicability overrides (spec 018, US4).

An operator can say a check applies, or does not apply, to individual repositories, with a
stated reason — the answer Hangar's repository facts cannot give (a Dockerfile that is a test
fixture, a personal repo kept to org rules). The override is Hangar's own data: stored per
(connection, repo, check) on the repo row, never written or dropped by a sync, moved by a rename
and deleted with the repo.

Every change is previewed first (:func:`impact`, which changes nothing) and recorded once per
repository it changes in the score history (``score_set_events``), so a score that moves because
of an override never reads as the repo getting better or worse. Operator-only: none of this is
reachable with an agent token (Constitution II).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from hangar.domain.checks import CATALOG
from hangar.domain.models import (
    AcceptanceScope,
    ApplicabilityOverride,
    Determination,
    Policy,
    Repo,
)
from hangar.domain.policy import RemediationMap, determination, repo_scored_checks
from hangar.persistence import repositories as repo_store
from hangar.services.catalog_acceptance import RepoRef
from hangar.services.score_impact import fleet_figure, repo_impact, sort_changes

MAX_REPOS = 500
MAX_REASON = 500
ANNOTATION_MAX = 512  # the score_set_events.annotation column

Decision = Literal["applies", "not_applicable"]


class OverrideError(Exception):
    """A request that cannot be applied: ``status`` and ``code`` are what the API returns."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(slots=True)
class _Plan:
    check_id: str
    decision: Decision | None  # None = clear
    reason: str | None
    policy: Policy
    remediations: RemediationMap
    repos: list[Repo]
    repos_after: list[Repo]
    targets: list[tuple[Repo, Repo]]  # (before, after) for each named repo, request order


def _validate_check(check_id: str, decision: Decision | None) -> None:
    check = CATALOG.get(check_id)
    if check is None:
        raise OverrideError(404, "unknown_check", f"not a catalog check: {check_id[:64]}")
    if decision == "applies" and check.applies_when is None:
        raise OverrideError(
            422,
            "no_rule",
            f"'{check_id}' applies to every repository already (it has no applicability rule), "
            "so it cannot be overridden to apply.",
        )


def _validate_reason(reason: str | None) -> str:
    text = (reason or "").strip()
    if not text:
        raise OverrideError(422, "blank_reason", "state a reason for the override")
    if len(text) > MAX_REASON:
        raise OverrideError(422, "reason_too_long", f"the reason is over {MAX_REASON} characters")
    return text


def _resolve(all_repos: list[Repo], refs: list[RepoRef]) -> list[Repo]:
    if not refs:
        raise OverrideError(422, "no_repos", "name at least one repository")
    if len(refs) > MAX_REPOS:
        raise OverrideError(422, "too_many_repos", f"at most {MAX_REPOS} repositories per request")
    by_key = {(r.connection_id, r.id): r for r in all_repos}
    missing = [
        f"{x.connection_id}/{x.repo_id}" for x in refs if (x.connection_id, x.repo_id) not in by_key
    ]
    if missing:
        raise OverrideError(404, "repo_not_found", f"no such repo: {', '.join(missing[:10])}")
    seen: set[tuple[str, str]] = set()
    out = []
    for x in refs:
        key = (x.connection_id, x.repo_id)
        if key not in seen:
            seen.add(key)
            out.append(by_key[key])
    return out


def _with_override(repo: Repo, check_id: str, override: ApplicabilityOverride | None) -> Repo:
    overrides = dict(repo.applicability_overrides)
    if override is None:
        overrides.pop(check_id, None)
    else:
        overrides[check_id] = override
    return repo.model_copy(update={"applicability_overrides": overrides})


async def _plan(
    session: AsyncSession,
    check_id: str,
    decision: Decision | None,
    reason: str | None,
    refs: list[RepoRef],
    *,
    actor: str,
    at: datetime,
) -> _Plan:
    _validate_check(check_id, decision)
    text = _validate_reason(reason) if decision is not None else None
    repos = await repo_store.list_repos(session)
    targets = _resolve(repos, refs)
    policy = await repo_store.get_policy(session)
    remediations = await repo_store.remediation_map(session)
    override = (
        ApplicabilityOverride(decision=decision, reason=text or "", by=actor, at=at)
        if decision is not None
        else None
    )
    changed = {(r.connection_id, r.id): _with_override(r, check_id, override) for r in targets}
    repos_after = [changed.get((r.connection_id, r.id), r) for r in repos]
    pairs = [(r, changed[(r.connection_id, r.id)]) for r in targets]
    return _Plan(check_id, decision, text, policy, remediations, repos, repos_after, pairs)


def counted_checks(repo: Repo, policy: Policy) -> list[str]:
    """The checks that count toward ``repo``'s score (its denominator), in catalog order:
    scored for it, not suppressed, and applicable (or undetermined)."""
    return [
        c.id
        for c in repo_scored_checks(repo, policy)
        if determination(repo, c.id, None)[0]
        not in (Determination.suppressed, Determination.not_applicable)
    ]


def _impact_from(plan: _Plan) -> dict[str, Any]:
    changes = []
    for before, after in plan.targets:
        row = repo_impact(
            before,
            after,
            plan.policy,
            plan.policy,
            plan.remediations,
            before_ids=counted_checks(before, plan.policy),
            after_ids=counted_checks(after, plan.policy),
        )
        if row is not None:
            changes.append(row)
    sort_changes(changes)
    return {
        "check_id": plan.check_id,
        "decision": plan.decision or "cleared",
        "repo_count": len(plan.targets),
        "affected_count": len(changes),
        "changed_count": sum(1 for r in changes if r["score_changes"]),
        "repos": changes,
        "fleet_before": fleet_figure(plan.repos, plan.policy, plan.remediations),
        "fleet_after": fleet_figure(plan.repos_after, plan.policy, plan.remediations),
    }


def annotation(
    check_id: str,
    decision: Decision | None,
    reason: str | None,
    added: list[str],
    removed: list[str],
) -> str:
    """The score-history annotation for one repo's override change, e.g.
    ``-1 check (pinned_deps: not applicable, operator: "Test fixture image")``. Bounded to the
    column's 512 characters."""
    if decision is None:
        prefix = "+1 check; " if added else "-1 check; " if removed else ""
        text = f"{prefix}override cleared ({check_id})"
    else:
        label = "applies" if decision == "applies" else "not applicable"
        count = "+1 check" if added else "-1 check" if removed else "override set"
        quoted = (reason or "").replace("\n", " ").replace('"', "'")
        text = f'{count} ({check_id}: {label}, operator: "{quoted}")'
    if len(text) > ANNOTATION_MAX:
        text = text[: ANNOTATION_MAX - 2] + "…)"
    return text


async def impact(
    session: AsyncSession,
    check_id: str,
    decision: Decision | None,
    reason: str | None,
    refs: list[RepoRef],
    *,
    actor: str = "preview",
) -> dict[str, Any]:
    """The dry run: what setting (``decision``) or clearing (``None``) the override would do to
    each named repo's score and to the fleet figure. Changes nothing."""
    plan = await _plan(session, check_id, decision, reason, refs, actor=actor, at=datetime.now(UTC))
    return _impact_from(plan)


async def apply(
    session: AsyncSession,
    check_id: str,
    decision: Decision | None,
    reason: str | None,
    refs: list[RepoRef],
    *,
    actor: str,
) -> dict[str, Any]:
    """Set (or, with ``decision=None``, clear) the override on every named repo, writing one
    score-history entry per repo whose stored override changed. Returns the impact applied
    (computed from the state the change was made against) and the entries written. All or
    nothing: a named repo removed before its write fails the request (``repo_not_found``) and
    no override or history entry is kept."""
    now = datetime.now(UTC)
    plan = await _plan(session, check_id, decision, reason, refs, actor=actor, at=now)
    result = _impact_from(plan)
    events: list[dict[str, Any]] = []
    for before, after in plan.targets:
        override = after.applicability_overrides.get(check_id)
        changed = await repo_store.set_applicability_override(
            session, before.connection_id, before.id, check_id, override
        )
        if changed is None:
            # The repo was removed after the impact was computed: the result would no longer be
            # the impact shown, so nothing is written (FR-021: the preview matches the result).
            await session.rollback()
            raise OverrideError(
                404,
                "repo_not_found",
                f"{before.connection_id}/{before.id} was removed while the override was being "
                "applied; nothing was changed — preview again",
            )
        if not changed:
            continue
        b_ids = counted_checks(before, plan.policy)
        a_ids = counted_checks(after, plan.policy)
        added = [c for c in a_ids if c not in b_ids]
        removed = [c for c in b_ids if c not in a_ids]
        events.append(
            await repo_store.append_score_set_event(
                session,
                {
                    "timestamp": now,
                    "actor": actor,
                    "scope": AcceptanceScope.repo.value,
                    "policy_id": plan.policy.id,
                    "connection_id": before.connection_id,
                    "repo_id": before.id,
                    "added": added,
                    "removed": removed,
                    "catalog_version_before": plan.policy.catalog_version,
                    "catalog_version_after": plan.policy.catalog_version,
                    "annotation": annotation(check_id, decision, plan.reason, added, removed),
                },
            )
        )
    await session.commit()
    return {"impact": result, "events": events}
