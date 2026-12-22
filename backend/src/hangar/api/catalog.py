"""Catalog & policy endpoints (FR-008, FR-009, FR-019, FR-020).

The catalog is data: toggling a check or changing a target mutates the single fleet-wide
policy and the scorecard recomputes — no dashboard code changes (Constitution IV, SC-005).
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.api.deps import actor_dep, session_dep
from hangar.domain.checks import CATALOG, GROUPS, all_checks
from hangar.domain.models import (
    AcceptanceScope,
    CheckState,
    FindingStatus,
    PolicyEntry,
    tier_label,
)
from hangar.domain.policy import advance_catalog_version, effective_status
from hangar.persistence import repositories as repo_store
from hangar.providers.inventory import check_observations
from hangar.services import catalog_acceptance
from hangar.services.catalog_acceptance import AcceptanceError, RepoRef

router = APIRouter(tags=["catalog"])


@router.get("/catalog")
async def catalog(session: AsyncSession = Depends(session_dep)) -> dict:
    policy = await repo_store.get_policy(session)
    repos = await repo_store.list_repos(session)
    remediations = await repo_store.remediation_map(session)
    total_repos = len(repos)

    groups = []
    enabled_count = 0
    for g in GROUPS:
        checks = []
        for c in (x for x in all_checks() if x.group == g):
            state = policy.state(c.id)
            enabled = state is CheckState.enabled
            enabled_count += 1 if enabled else 0
            statuses = [effective_status(r, c.id, remediations) for r in repos]
            passes = sum(1 for st in statuses if st is FindingStatus.passing)
            checks.append(
                {
                    "id": c.id,
                    "label": c.label,
                    "group": c.group,
                    "tier": c.tier.value,
                    "tier_label": tier_label(c.tier),
                    "enabled": enabled,
                    # Issue #263: enabled / disabled / preview (no policy entry — evaluated and
                    # shown, not scored), the catalog version it arrived in, its failures (so a
                    # preview check's fails stay visible) and how many repos scored it alone.
                    "state": state.value,
                    "introduced_in": c.introduced_in,
                    "fail_count": sum(1 for st in statuses if st is FindingStatus.fail),
                    # Spec 018: which repositories the check applies to (structured, None =
                    # every repository), how many it does not apply to, and how many of those
                    # decisions an operator override made. ``pass_count`` never counts them.
                    "applies_when": (
                        c.applies_when.model_dump(mode="json") if c.applies_when else None
                    ),
                    "not_applicable_count": sum(
                        1 for st in statuses if st is FindingStatus.not_applicable
                    ),
                    "override_count": sum(1 for r in repos if c.id in r.applicability_overrides),
                    "repo_accepted_count": sum(1 for r in repos if c.id in r.accepted_checks),
                    "has_target": c.has_target,
                    "target": policy.target(c.id),
                    "pass_count": passes,
                    "repo_count": total_repos,
                    "doc_url": c.doc_url,
                    # What each provider observes, the grant it needs and the fallback — so a
                    # score traces to catalog evidence (spec 004).
                    "observations": check_observations(c),
                }
            )
        groups.append({"group": g, "checks": checks})

    return {
        "enabled_count": enabled_count,
        "total_count": len(all_checks()),
        "groups": groups,
        # "N new checks since your policy" (issue #263).
        **catalog_acceptance.catalog_status(policy, repos),
    }


@router.get("/policy")
async def get_policy(session: AsyncSession = Depends(session_dep)) -> dict:
    policy = await repo_store.get_policy(session)
    return policy.model_dump()


class RepoTarget(BaseModel):
    connection_id: str
    repo_id: str


class AcceptanceBody(BaseModel):
    """Which preview checks to accept into the score, and where (issue #263)."""

    scope: AcceptanceScope
    check_ids: list[str] = Field(min_length=1)
    # ``policy`` scope: the policy to change (default ``default``). Ignored at other scopes.
    policy_id: str | None = None
    # ``repo`` scope: the repos to opt in, addressed connection-scoped.
    repos: list[RepoTarget] = Field(default_factory=list)


class WithdrawBody(BaseModel):
    check_ids: list[str] = Field(min_length=1)
    repos: list[RepoTarget] = Field(min_length=1)


def _refs(targets: list[RepoTarget]) -> list[RepoRef]:
    return [RepoRef(t.connection_id, t.repo_id) for t in targets]


def _http(exc: AcceptanceError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.message)


@router.post("/policy/acceptance/preview")
async def preview_acceptance(
    body: AcceptanceBody, session: AsyncSession = Depends(session_dep)
) -> dict:
    """Dry run: which repos' scores would change, and by how much. Changes nothing."""
    try:
        return await catalog_acceptance.impact(
            session,
            body.scope,
            body.check_ids,
            policy_id=body.policy_id,
            repo_refs=_refs(body.repos),
        )
    except AcceptanceError as exc:
        raise _http(exc) from exc


@router.post("/policy/acceptance")
async def accept_checks(
    body: AcceptanceBody,
    session: AsyncSession = Depends(session_dep),
    actor: str = Depends(actor_dep),
) -> dict:
    """Accept preview checks into the score at the given scope (operator action, Constitution II)."""
    try:
        return await catalog_acceptance.accept(
            session,
            body.scope,
            body.check_ids,
            actor=actor,
            policy_id=body.policy_id,
            repo_refs=_refs(body.repos),
        )
    except AcceptanceError as exc:
        raise _http(exc) from exc


@router.post("/policy/acceptance/withdraw/preview")
async def preview_withdrawal(
    body: WithdrawBody, session: AsyncSession = Depends(session_dep)
) -> dict:
    """Dry run of withdrawing per-repo acceptances. Changes nothing."""
    try:
        return await catalog_acceptance.impact(
            session,
            AcceptanceScope.repo,
            body.check_ids,
            repo_refs=_refs(body.repos),
            withdraw=True,
        )
    except AcceptanceError as exc:
        raise _http(exc) from exc


@router.post("/policy/acceptance/withdraw")
async def withdraw_checks(
    body: WithdrawBody,
    session: AsyncSession = Depends(session_dep),
    actor: str = Depends(actor_dep),
) -> dict:
    """Withdraw preview checks from individual repos' scores."""
    try:
        return await catalog_acceptance.withdraw(
            session, body.check_ids, actor=actor, repo_refs=_refs(body.repos)
        )
    except AcceptanceError as exc:
        raise _http(exc) from exc


@router.get("/policy/history")
async def policy_history(session: AsyncSession = Depends(session_dep)) -> dict:
    """The score history's annotations: every change to a scored check set, newest first."""
    return {"events": await repo_store.list_score_set_events(session)}


class PolicyPatch(BaseModel):
    check_id: str
    enabled: bool | None = None
    params: dict | None = None


@router.patch("/policy")
async def patch_policy(
    patch: PolicyPatch,
    session: AsyncSession = Depends(session_dep),
    actor: str = Depends(actor_dep),
) -> dict:
    policy = await repo_store.get_policy(session)
    before = policy.model_copy(deep=True)
    entry = policy.entry(patch.check_id)
    if entry is None:
        entry = PolicyEntry(check_id=patch.check_id)
        policy.entries.append(entry)
    if patch.enabled is not None:
        entry.enabled = patch.enabled
    if patch.params is not None:
        entry.params = {**entry.params, **patch.params}
    # Toggling a preview check on or off reviews it; when that completes a catalog version the
    # policy's recorded version moves forward (issue #263).
    if patch.check_id in CATALOG:
        advance_catalog_version(policy)
    await repo_store.save_policy(session, policy, commit=False)
    # A toggle that changes which checks are scored is recorded in the score history.
    event = catalog_acceptance.policy_toggle_event(datetime.now(UTC), actor, before, policy)
    if event is not None:
        await repo_store.append_score_set_event(session, event)
    await session.commit()
    return policy.model_dump()
