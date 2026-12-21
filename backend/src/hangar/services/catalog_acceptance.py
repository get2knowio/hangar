"""Accepting preview checks into the score, at install, policy or repo scope (issue #263).

A catalog check the stored policy has no entry for is in **preview**: evaluated and shown, in
neither the numerator nor the denominator. Moving it into the score is an operator action
(Constitution II) at one of three scopes:

- ``install`` — every policy (today, the one ``default`` policy); moves the policy's recorded
  catalog version forward. The usual path.
- ``policy`` — one named policy. With a single policy this is the same change as ``install``;
  the scope exists so a future multi-policy model needs no new endpoint.
- ``repo`` — individual repos opt the check into their own score, e.g. to pilot it where it is
  known to fit. The repo's breakdown names the checks it scores beyond the policy.

:func:`impact` is the dry run the UI shows before the operator confirms: which repos' scores
change and by how much, computed with the same :func:`~hangar.domain.policy.score_breakdown`
every score surface uses. :func:`accept` / :func:`withdraw` apply a change and append one
score-set history entry per change (:func:`annotation`) — nothing here runs on upgrade.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from hangar.domain.checks import BASELINE_CATALOG_VERSION, CATALOG, CATALOG_VERSION
from hangar.domain.models import (
    AcceptanceScope,
    CheckState,
    Policy,
    Repo,
    ScoreBreakdown,
    tier_label,
)
from hangar.domain.policy import (
    NotInPreview,
    RemediationMap,
    accept_into_policy,
    fleet_score,
    preview_checks,
    repo_scored_checks,
    score_breakdown,
)
from hangar.persistence import repositories as repo_store


class AcceptanceError(Exception):
    """A request that cannot be applied: ``status`` is the HTTP status the API returns."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True, slots=True)
class RepoRef:
    connection_id: str
    repo_id: str


def annotation(added: list[str], removed: list[str]) -> str:
    """The score-history annotation for a scored-set change, e.g. ``+1 check (readme_badges)``."""
    parts = []
    for sign, ids in (("+", added), ("-", removed)):
        if ids:
            noun = "check" if len(ids) == 1 else "checks"
            parts.append(f"{sign}{len(ids)} {noun} ({', '.join(ids)})")
    return "; ".join(parts)


def check_summary(check_id: str) -> dict[str, Any]:
    c = CATALOG[check_id]
    return {
        "id": c.id,
        "label": c.label,
        "group": c.group,
        "tier": c.tier.value,
        "tier_label": tier_label(c.tier),
        "introduced_in": c.introduced_in,
    }


def catalog_status(policy: Policy, repos: list[Repo]) -> dict[str, Any]:
    """What the "N new checks since your policy" notice shows: the running catalog version, the
    version the policy was reviewed against, and every check in preview under it."""
    new = []
    for c in preview_checks(policy):
        entry = check_summary(c.id)
        entry["repo_accepted_count"] = sum(1 for r in repos if c.id in r.accepted_checks)
        new.append(entry)
    return {
        "catalog_version": CATALOG_VERSION,
        "baseline_catalog_version": BASELINE_CATALOG_VERSION,
        "policy_catalog_version": policy.catalog_version,
        "preview_count": len(new),
        "new_checks": new,
    }


def _validate_check_ids(check_ids: list[str]) -> list[str]:
    if not check_ids:
        raise AcceptanceError(422, "name at least one check")
    unknown = [c for c in check_ids if c not in CATALOG]
    if unknown:
        raise AcceptanceError(404, f"not a catalog check: {', '.join(unknown)}")
    # De-duplicated, in catalog order (stable across requests that list them differently).
    wanted = set(check_ids)
    return [c for c in CATALOG if c in wanted]


def _require_preview(policy: Policy, check_ids: list[str]) -> None:
    not_preview = [
        f"{c} ({policy.state(c).value})"
        for c in check_ids
        if policy.state(c) is not CheckState.preview
    ]
    if not_preview:
        raise AcceptanceError(
            409,
            f"not in preview under policy '{policy.id}': {', '.join(not_preview)}",
        )


async def _target_policies(
    session: AsyncSession, scope: AcceptanceScope, policy_id: str | None
) -> list[Policy]:
    if scope is AcceptanceScope.install:
        return await repo_store.list_policies(session)
    pid = policy_id or "default"
    policy = await repo_store.get_policy_by_id(session, pid)
    if policy is None:
        raise AcceptanceError(404, f"no policy '{pid}'")
    return [policy]


def _resolve_repos(all_repos: list[Repo], refs: list[RepoRef]) -> list[Repo]:
    if not refs:
        raise AcceptanceError(422, "repo scope needs at least one repo")
    by_key = {(r.connection_id, r.id): r for r in all_repos}
    missing = [
        f"{x.connection_id}/{x.repo_id}" for x in refs if (x.connection_id, x.repo_id) not in by_key
    ]
    if missing:
        raise AcceptanceError(404, f"no such repo: {', '.join(missing)}")
    seen: set[tuple[str, str]] = set()
    out = []
    for x in refs:
        key = (x.connection_id, x.repo_id)
        if key not in seen:
            seen.add(key)
            out.append(by_key[key])
    return out


def _brief(b: ScoreBreakdown) -> dict[str, Any]:
    return {
        "score_pct": b.score_pct,
        "measured": b.measured,
        "numerator": b.numerator,
        "denominator": b.denominator,
    }


def _repo_impact(
    before_repo: Repo,
    after_repo: Repo,
    before_policy: Policy,
    after_policy: Policy,
    remediations: RemediationMap,
) -> dict[str, Any] | None:
    """One repo's before/after, or None when its scored set does not change."""
    before_ids = [c.id for c in repo_scored_checks(before_repo, before_policy)]
    after_ids = [c.id for c in repo_scored_checks(after_repo, after_policy)]
    if before_ids == after_ids:
        return None
    b = score_breakdown(before_repo, before_policy, remediations)
    a = score_breakdown(after_repo, after_policy, remediations)
    delta = (
        a.score_pct - b.score_pct if a.score_pct is not None and b.score_pct is not None else None
    )
    return {
        "connection_id": before_repo.connection_id,
        "repo_id": before_repo.id,
        "added": [c for c in after_ids if c not in before_ids],
        "removed": [c for c in before_ids if c not in after_ids],
        "before": _brief(b),
        "after": _brief(a),
        "delta": delta,
        "score_changes": b.score_pct != a.score_pct or b.measured != a.measured,
    }


@dataclass(slots=True)
class _Plan:
    scope: AcceptanceScope
    check_ids: list[str]
    policies_before: list[Policy]
    policies_after: list[Policy]
    targets: list[Repo]  # repo scope only
    repos: list[Repo]
    repos_after: list[Repo]
    remediations: RemediationMap


async def _plan(
    session: AsyncSession,
    scope: AcceptanceScope,
    check_ids: list[str],
    *,
    policy_id: str | None,
    repo_refs: list[RepoRef],
    withdraw: bool = False,
) -> _Plan:
    ids = _validate_check_ids(check_ids)
    repos = await repo_store.list_repos(session)
    remediations = await repo_store.remediation_map(session)
    default = await repo_store.get_policy(session)
    if scope is AcceptanceScope.repo:
        targets = _resolve_repos(repos, repo_refs)
        if not withdraw:
            _require_preview(default, ids)
        target_keys = {(r.connection_id, r.id) for r in targets}
        repos_after = []
        for r in repos:
            if (r.connection_id, r.id) not in target_keys:
                repos_after.append(r)
                continue
            accepted = set(r.accepted_checks)
            accepted = accepted - set(ids) if withdraw else accepted | set(ids)
            repos_after.append(r.model_copy(update={"accepted_checks": sorted(accepted)}))
        return _Plan(scope, ids, [default], [default], targets, repos, repos_after, remediations)
    if withdraw:
        raise AcceptanceError(422, "only a repo-scope acceptance can be withdrawn")
    policies = await _target_policies(session, scope, policy_id)
    after: list[Policy] = []
    applied_any = False
    for p in policies:
        clone = p.model_copy(deep=True)
        pending = [c for c in ids if clone.state(c) is CheckState.preview]
        if scope is AcceptanceScope.policy or len(policies) == 1:
            _require_preview(clone, ids)
        if pending:
            try:
                accept_into_policy(clone, pending)
            except NotInPreview as exc:  # pragma: no cover - guarded by _require_preview
                raise AcceptanceError(409, str(exc)) from exc
            applied_any = True
        after.append(clone)
    if not applied_any:
        raise AcceptanceError(409, "none of the named checks is in preview under any policy")
    return _Plan(scope, ids, policies, after, [], repos, repos, remediations)


def _impact_from(plan: _Plan) -> dict[str, Any]:
    # Scores are computed against the default policy — the one every score surface uses.
    before_policy = plan.policies_before[0]
    after_policy = plan.policies_after[0]
    changes = []
    for before_repo, after_repo in zip(plan.repos, plan.repos_after, strict=True):
        row = _repo_impact(before_repo, after_repo, before_policy, after_policy, plan.remediations)
        if row is not None:
            changes.append(row)
    # Largest drops first; repos whose score cannot be compared (unmeasured) last.
    changes.sort(
        key=lambda r: (r["delta"] is None, r["delta"] or 0, r["connection_id"], r["repo_id"])
    )
    fb = fleet_score([score_breakdown(r, before_policy, plan.remediations) for r in plan.repos])
    fa = fleet_score(
        [score_breakdown(r, after_policy, plan.remediations) for r in plan.repos_after]
    )
    return {
        "scope": plan.scope.value,
        "policy_id": None if plan.scope is AcceptanceScope.install else before_policy.id,
        "checks": [check_summary(c) for c in plan.check_ids],
        "repo_count": len(plan.repos)
        if plan.scope is not AcceptanceScope.repo
        else len(plan.targets),
        "affected_count": len(changes),
        "changed_count": sum(1 for r in changes if r["score_changes"]),
        "repos": changes,
        "fleet_before": {"compliance_pct": fb[0], "measured_repo_count": fb[2]},
        "fleet_after": {"compliance_pct": fa[0], "measured_repo_count": fa[2]},
        "catalog_version_before": before_policy.catalog_version,
        "catalog_version_after": after_policy.catalog_version,
    }


async def impact(
    session: AsyncSession,
    scope: AcceptanceScope,
    check_ids: list[str],
    *,
    policy_id: str | None = None,
    repo_refs: list[RepoRef] | None = None,
    withdraw: bool = False,
) -> dict[str, Any]:
    """The dry run: what accepting (or withdrawing) would do to every affected repo's score.
    Changes nothing."""
    plan = await _plan(
        session, scope, check_ids, policy_id=policy_id, repo_refs=repo_refs or [], withdraw=withdraw
    )
    return _impact_from(plan)


async def accept(
    session: AsyncSession,
    scope: AcceptanceScope,
    check_ids: list[str],
    *,
    actor: str,
    policy_id: str | None = None,
    repo_refs: list[RepoRef] | None = None,
) -> dict[str, Any]:
    """Apply an acceptance and record it in the score-set history. Returns the impact that was
    applied (computed from the state the change was made against), the history entries
    written, and the default policy as it now stands."""
    plan = await _plan(session, scope, check_ids, policy_id=policy_id, repo_refs=repo_refs or [])
    result = _impact_from(plan)
    now = datetime.now(UTC)
    events: list[dict[str, Any]] = []
    if scope is AcceptanceScope.repo:
        for r in plan.targets:
            changed = await repo_store.set_repo_acceptance(
                session,
                r.connection_id,
                r.id,
                accept=plan.check_ids,
                withdraw=[],
                actor=actor,
                at=now,
            )
            if changed and changed[0]:
                events.append(
                    await repo_store.append_score_set_event(
                        session,
                        _event(now, actor, scope, plan.policies_before[0], r, changed[0], []),
                    )
                )
    else:
        for before, after in zip(plan.policies_before, plan.policies_after, strict=True):
            added = [c for c in plan.check_ids if before.state(c) is CheckState.preview]
            if not added:
                continue
            await repo_store.save_policy(session, after, commit=False)
            events.append(
                await repo_store.append_score_set_event(
                    session, _event(now, actor, scope, before, None, added, [], after)
                )
            )
    await session.commit()
    policy = await repo_store.get_policy(session)
    return {"impact": result, "events": events, "policy": policy.model_dump()}


async def withdraw(
    session: AsyncSession,
    check_ids: list[str],
    *,
    actor: str,
    repo_refs: list[RepoRef],
) -> dict[str, Any]:
    """Withdraw per-repo acceptances (the policy's own state is changed with ``PATCH /policy``)."""
    plan = await _plan(
        session, AcceptanceScope.repo, check_ids, policy_id=None, repo_refs=repo_refs, withdraw=True
    )
    result = _impact_from(plan)
    now = datetime.now(UTC)
    events = []
    for r in plan.targets:
        changed = await repo_store.set_repo_acceptance(
            session, r.connection_id, r.id, accept=[], withdraw=plan.check_ids, actor=actor, at=now
        )
        if changed and changed[1]:
            # Only a withdrawn PREVIEW check changes the scored set; one the policy scores
            # anyway (or has disabled) is recorded as removed from the repo's acceptances.
            events.append(
                await repo_store.append_score_set_event(
                    session,
                    _event(
                        now, actor, AcceptanceScope.repo, plan.policies_before[0], r, [], changed[1]
                    ),
                )
            )
    await session.commit()
    policy = await repo_store.get_policy(session)
    return {"impact": result, "events": events, "policy": policy.model_dump()}


def _event(
    now: datetime,
    actor: str,
    scope: AcceptanceScope | str,
    policy: Policy,
    repo: Repo | None,
    added: list[str],
    removed: list[str],
    after: Policy | None = None,
) -> dict[str, Any]:
    return {
        "timestamp": now,
        "actor": actor,
        "scope": scope.value if isinstance(scope, AcceptanceScope) else scope,
        "policy_id": policy.id,
        "connection_id": repo.connection_id if repo else None,
        "repo_id": repo.id if repo else None,
        "added": added,
        "removed": removed,
        "catalog_version_before": policy.catalog_version,
        "catalog_version_after": (after or policy).catalog_version,
        "annotation": annotation(added, removed),
    }


def policy_toggle_event(
    now: datetime, actor: str, before: Policy, after: Policy
) -> dict[str, Any] | None:
    """The history entry for a ``PATCH /policy`` that changed which checks the policy scores,
    or None when the scored set is unchanged (e.g. only a target moved)."""
    before_ids = {c for c in CATALOG if before.is_enabled(c)}
    after_ids = {c for c in CATALOG if after.is_enabled(c)}
    added = [c for c in CATALOG if c in after_ids - before_ids]
    removed = [c for c in CATALOG if c in before_ids - after_ids]
    if not added and not removed:
        return None
    return _event(now, actor, AcceptanceScope.policy, before, None, added, removed, after)
