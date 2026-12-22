"""Applicability override endpoints (spec 018, US4) — operator-only.

Behind the operator access boundary like ``/policy/acceptance``; never mounted on the agent API
or MCP (Constitution II). Each change has a dry run that changes nothing.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.api.deps import actor_dep, session_dep
from hangar.services import applicability_overrides as overrides
from hangar.services.applicability_overrides import MAX_REASON, MAX_REPOS, OverrideError
from hangar.services.catalog_acceptance import RepoRef

router = APIRouter(tags=["catalog"], prefix="/applicability/overrides")


class RepoTarget(BaseModel):
    connection_id: str
    repo_id: str


class OverrideRequest(BaseModel):
    check_id: str
    decision: Literal["applies", "not_applicable"]
    reason: str = Field(min_length=1, max_length=MAX_REASON)
    repos: list[RepoTarget] = Field(min_length=1, max_length=MAX_REPOS)


class ClearOverrideRequest(BaseModel):
    check_id: str
    repos: list[RepoTarget] = Field(min_length=1, max_length=MAX_REPOS)


def _refs(targets: list[RepoTarget]) -> list[RepoRef]:
    return [RepoRef(t.connection_id, t.repo_id) for t in targets]


def _http(exc: OverrideError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message})


@router.post("/preview")
async def preview_override(
    body: OverrideRequest, session: AsyncSession = Depends(session_dep)
) -> dict:
    """Dry run of setting an override: which repos' scores move, and by how much."""
    try:
        return await overrides.impact(
            session, body.check_id, body.decision, body.reason, _refs(body.repos)
        )
    except OverrideError as exc:
        raise _http(exc) from exc


@router.post("")
async def set_override(
    body: OverrideRequest,
    session: AsyncSession = Depends(session_dep),
    actor: str = Depends(actor_dep),
) -> dict:
    """Set the override on every named repo; one score-history entry per repo it changes."""
    try:
        return await overrides.apply(
            session, body.check_id, body.decision, body.reason, _refs(body.repos), actor=actor
        )
    except OverrideError as exc:
        raise _http(exc) from exc


@router.post("/clear/preview")
async def preview_clear(
    body: ClearOverrideRequest, session: AsyncSession = Depends(session_dep)
) -> dict:
    """Dry run of clearing the override (the derived decision returns)."""
    try:
        return await overrides.impact(session, body.check_id, None, None, _refs(body.repos))
    except OverrideError as exc:
        raise _http(exc) from exc


@router.post("/clear")
async def clear_override(
    body: ClearOverrideRequest,
    session: AsyncSession = Depends(session_dep),
    actor: str = Depends(actor_dep),
) -> dict:
    """Clear the override; a repo with none for the check is a no-op (no history entry)."""
    try:
        return await overrides.apply(
            session, body.check_id, None, None, _refs(body.repos), actor=actor
        )
    except OverrideError as exc:
        raise _http(exc) from exc
