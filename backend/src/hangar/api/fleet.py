"""Fleet endpoints: /fleet/overview and /fleet/scorecard (FR-001–FR-007)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.api.deps import load_fleet, session_dep
from hangar.services.freshness import fleet_freshness
from hangar.services.overview import build_overview
from hangar.services.scorecard import build_scorecard
from hangar.services.sync import format_relative

router = APIRouter(tags=["fleet"])


@router.get("/fleet/overview")
async def overview(
    connection: str = Query("all"),
    session: AsyncSession = Depends(session_dep),
) -> dict:
    ctx = await load_fleet(session, connection)
    if connection != "all" and connection in ctx.connections:
        synced = format_relative(ctx.connections[connection].last_sync_at)
    else:
        # Fleet-wide, the WEAKEST link: the oldest last success among the connections, and
        # "never" if any has none — one fresh connection must never hide a stale one
        # (spec 006 FR-005; Constitution VIII — computed, never a hardcoded value).
        syncs = [c.last_sync_at for c in ctx.connections.values()]
        synced = (
            format_relative(min(s for s in syncs if s is not None))
            if syncs and all(s is not None for s in syncs)
            else "never"
        )
    return build_overview(
        ctx.repos,
        ctx.connections,
        ctx.policy,
        ctx.remediations,
        synced=synced,
        freshness=fleet_freshness(ctx.connections.values(), ctx.repos),
    )


@router.get("/fleet/scorecard")
async def scorecard(
    connection: str = Query("all"),
    failing_only: bool = Query(False),
    session: AsyncSession = Depends(session_dep),
) -> dict:
    ctx = await load_fleet(session, connection)
    return build_scorecard(
        ctx.repos, ctx.connections, ctx.policy, ctx.remediations, failing_only=failing_only
    )
