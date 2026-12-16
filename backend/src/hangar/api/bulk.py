"""Safe bulk remediation endpoints (spec 011): plan → confirm → execute, with history.

Planning and the run operations are explicit operator actions behind the same access
boundary as every ``/api/v1`` route. Reading a run never calls a provider; its counts are
computed from the durable per-target history on each read.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import JSONResponse

from hangar.api.deps import actor_dep, session_dep
from hangar.config import get_settings
from hangar.domain.checks import CATALOG
from hangar.services import fleet_remediation as bulk
from hangar.services.fleet_remediation import BulkError

router = APIRouter(tags=["remediation"])


class BulkTargetRef(BaseModel):
    connection_id: str
    repo_id: str


class BulkPlanBody(BaseModel):
    # The scorecard's connection scope; null/empty = every connection.
    connection_ids: list[str] | None = None
    # An optional explicit subset; every pair must also be inside ``connection_ids``.
    targets: list[BulkTargetRef] | None = None


def _refused(err: BulkError) -> JSONResponse:
    return JSONResponse(
        status_code=err.status, content={"detail": {"code": err.code, "message": str(err)}}
    )


@router.post("/checks/{check_id}/bulk-plans", response_model=None)
async def create_bulk_plan(
    check_id: str,
    body: BulkPlanBody,
    session: AsyncSession = Depends(session_dep),
    actor: str = Depends(actor_dep),
) -> dict | JSONResponse:
    """Enumerate and preview every in-scope target; freeze it as a plan. Writes nothing."""
    if check_id not in CATALOG:
        raise HTTPException(status_code=404, detail="check not found")
    try:
        run_id = await bulk.create_plan(
            session,
            check_id=check_id,
            connection_ids=body.connection_ids or None,
            targets=[(t.connection_id, t.repo_id) for t in body.targets] if body.targets else None,
            actor=actor,
        )
        run = await bulk.load(session, run_id)
    except BulkError as err:
        return _refused(err)
    return await bulk.run_view(session, run, with_targets=True)


@router.get("/bulk-runs")
async def list_bulk_runs(limit: int = 20, session: AsyncSession = Depends(session_dep)) -> dict:
    runs = await bulk.list_view(session, max(1, min(limit, 100)))
    return {"runs": runs, "bulk_writes_enabled": get_settings().bulk_writes}


@router.get("/bulk-runs/{run_id}", response_model=None)
async def get_bulk_run(
    run_id: str, session: AsyncSession = Depends(session_dep)
) -> dict | JSONResponse:
    try:
        run = await bulk.load(session, run_id)
    except BulkError as err:
        return _refused(err)
    return await bulk.run_view(session, run, with_targets=True)


async def _operate(
    op: Callable[[AsyncSession, str, str], Awaitable[None]],
    run_id: str,
    session: AsyncSession,
    actor: str,
    status: int,
) -> JSONResponse:
    try:
        await op(session, run_id, actor)
        run = await bulk.load(session, run_id)
    except BulkError as err:
        return _refused(err)
    return JSONResponse(
        status_code=status, content=await bulk.run_view(session, run, with_targets=True)
    )


@router.post("/bulk-runs/{run_id}/confirm", response_model=None)
async def confirm_bulk_run(
    run_id: str, session: AsyncSession = Depends(session_dep), actor: str = Depends(actor_dep)
) -> JSONResponse:
    """The operator's consent to the frozen plan: execution starts in the background."""
    return await _operate(bulk.confirm, run_id, session, actor, 202)


@router.post("/bulk-runs/{run_id}/resume", response_model=None)
async def resume_bulk_run(
    run_id: str, session: AsyncSession = Depends(session_dep), actor: str = Depends(actor_dep)
) -> JSONResponse:
    return await _operate(bulk.resume, run_id, session, actor, 202)


@router.post("/bulk-runs/{run_id}/retry", response_model=None)
async def retry_bulk_run(
    run_id: str, session: AsyncSession = Depends(session_dep), actor: str = Depends(actor_dep)
) -> JSONResponse:
    """Re-run ONLY the failed targets, each revalidated in full."""
    return await _operate(bulk.retry, run_id, session, actor, 202)


@router.post("/bulk-runs/{run_id}/cancel", response_model=None)
async def cancel_bulk_run(
    run_id: str, session: AsyncSession = Depends(session_dep), actor: str = Depends(actor_dep)
) -> JSONResponse:
    return await _operate(bulk.cancel, run_id, session, actor, 200)
