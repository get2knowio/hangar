"""Operator endpoints that issue, list and revoke MCP agent tokens (spec 008), and switch the
agent channel itself on or off (``/access/agent-access``; ``services/agent_access.py``), and
scope the service token (``/access/agent-access/service-token``;
``services/service_token_scope.py``).

Under ``HANGAR_AGENT_AUTH=platform`` an authenticating platform in front of Hangar owns agent
identity and access: issuing answers 409 ``agent_tokens_platform_managed``, while listing and
revoking keep working so tokens issued earlier stay visible and can be cleaned up.

These sit under ``/api/v1/access/`` — behind the normal spec-003 access boundary, so only an
operator who has already been admitted can reach them. An agent token is NOT accepted here
(the middleware honours tokens only under ``/api/v1/agent/``), so an agent can never mint or
extend its own access.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.agent_contract import (
    MAX_FIX_PR_TOKEN_DAYS,
    AgentAccessSetting,
    AgentAccessUpdate,
    AgentAuthMode,
    AgentScope,
    AgentTokenList,
    IssuedToken,
    IssueTokenBody,
    RevokedToken,
    ServiceTokenScopeUpdate,
)
from hangar.api.deps import actor_dep, session_dep, settings_dep
from hangar.auth.agent_tokens import new_token, token_info
from hangar.config import Settings
from hangar.persistence import repositories as repo_store
from hangar.persistence.models import AgentTokenRow
from hangar.services import agent_access, service_token_scope

log = structlog.get_logger(__name__)

router = APIRouter(tags=["agent-access"])

# The 409 code for an issue request while HANGAR_AGENT_AUTH=platform.
PLATFORM_MANAGED_CODE = "agent_tokens_platform_managed"


async def _setting(session: AsyncSession, settings: Settings) -> AgentAccessSetting:
    """The switch's state with the service token's scope (when it is configured)."""
    state = await agent_access.resolve(session, settings)
    scope = (
        await service_token_scope.resolve(session, settings)
        if settings.agent_service_token is not None
        else None
    )
    return state.to_contract(settings, scope)


@router.get("/access/agent-tokens", response_model=AgentTokenList)
async def list_agent_tokens(
    session: AsyncSession = Depends(session_dep), settings: Settings = Depends(settings_dep)
) -> AgentTokenList:
    rows = (
        (await session.execute(select(AgentTokenRow).order_by(AgentTokenRow.created_at.desc())))
        .scalars()
        .all()
    )
    state = await agent_access.resolve(session, settings)
    return AgentTokenList(
        agent_access_enabled=state.enabled,
        agent_auth=settings.agent_auth,
        agent_fix_pr_enabled=settings.agent_fix_pr,
        scopes_available=[
            s for s in AgentScope if s is not AgentScope.fix_pr or settings.agent_fix_pr
        ],
        tokens=[token_info(r, settings, channel_open=state.enabled) for r in rows],
    )


@router.post("/access/agent-tokens", response_model=IssuedToken, status_code=201)
async def issue_agent_token(
    body: IssueTokenBody,
    request: Request,
    session: AsyncSession = Depends(session_dep),
    settings: Settings = Depends(settings_dep),
    actor: str = Depends(actor_dep),
) -> IssuedToken:
    if settings.agent_auth is AgentAuthMode.platform:
        # Checked first: it does not change with the switch, and nothing here is stored.
        raise HTTPException(
            status_code=409,
            detail={
                "code": PLATFORM_MANAGED_CODE,
                "message": "Agent tokens are managed by the authenticating platform in front of "
                "Hangar (HANGAR_AGENT_AUTH=platform), so Hangar issues none. Give the agent "
                "access through that platform; tokens issued earlier are listed and can be "
                "revoked.",
            },
        )
    state = await agent_access.resolve(session, settings)
    if not state.enabled:
        raise HTTPException(
            status_code=409,
            detail="Agent access is off, so no agent token can be issued. "
            + (
                "The host operator locked it off (HANGAR_AGENT_ACCESS_LOCKED); they must set "
                "HANGAR_AGENT_ACCESS=true and restart Hangar."
                if state.locked
                else "Turn agent access on (Providers → Agent access) first."
            ),
        )
    mode = settings.access_mode
    if mode is None:  # unreachable past the startup gate; never issue without a mode
        raise HTTPException(status_code=409, detail="No access mode is configured.")

    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Name the token (who or what will use it).")
    connection_ids = list(dict.fromkeys(body.connection_ids))
    for cid in connection_ids:
        if await repo_store.get_connection_row(session, cid) is None:
            raise HTTPException(status_code=422, detail=f"Unknown connection '{cid}'.")
    repos = None
    if body.repos is not None:
        repos = []
        for ref in body.repos:
            if ref.connection_id not in connection_ids:
                raise HTTPException(
                    status_code=422,
                    detail=f"Repo '{ref.repo_id}' names connection '{ref.connection_id}', "
                    "which is not in this token's connection list.",
                )
            if await repo_store.get_repo(session, ref.repo_id, ref.connection_id) is None:
                raise HTTPException(
                    status_code=422,
                    detail=f"Unknown repo '{ref.repo_id}' on connection '{ref.connection_id}'.",
                )
            item = {"connection_id": ref.connection_id, "repo_id": ref.repo_id}
            if item not in repos:
                repos.append(item)
    # findings:read is the floor every agent tool needs; verify is opt-in on top.
    scopes = [AgentScope.findings_read.value]
    if AgentScope.verify in body.scopes:
        scopes.append(AgentScope.verify.value)
    # fix:pr (spec 012) is the one write scope: only while the instance allows agent fix PRs,
    # only for named repositories, and only short-lived.
    if AgentScope.fix_pr in body.scopes:
        if not settings.agent_fix_pr:
            raise HTTPException(
                status_code=409,
                detail="Agent fix pull requests are disabled. Set HANGAR_AGENT_FIX_PR=true and "
                "restart Hangar before issuing a fix:pr token.",
            )
        if not repos:
            raise HTTPException(
                status_code=422,
                detail="A fix:pr token must name the repositories it may open pull requests "
                "for; a connection-wide write token is not issued.",
            )
        if body.expires_in_days > MAX_FIX_PR_TOKEN_DAYS:
            raise HTTPException(
                status_code=422,
                detail=f"A fix:pr token expires within {MAX_FIX_PR_TOKEN_DAYS} days.",
            )
        scopes.append(AgentScope.fix_pr.value)

    # Record who issued it (and, in oidc mode, the identity the allowlist is checked
    # against later) so the token dies when the issuer is no longer admitted.
    issuer_sub = None
    issuer_groups = None
    if "session" in request.scope:
        sess = request.session
        issuer_sub = str(sess.get("sub")) if sess.get("sub") else None
        groups = sess.get("groups")
        issuer_groups = [str(g) for g in groups] if isinstance(groups, list) else None

    token_id, plaintext, digest = new_token()
    now = datetime.now(UTC)
    row = AgentTokenRow(
        id=token_id,
        name=name,
        token_hash=digest,
        scopes=scopes,
        connection_ids=connection_ids,
        repos=repos,
        issued_by=actor,
        issuer_sub=issuer_sub,
        issuer_groups=issuer_groups,
        issued_access_mode=mode.value,
        created_at=now,
        expires_at=now + timedelta(days=body.expires_in_days),
    )
    session.add(row)
    await session.commit()
    log.info(
        "agent_token.issued",
        token_id=token_id,
        actor=actor,
        scopes=scopes,
        connections=connection_ids,
        expires_at=row.expires_at.isoformat(),
    )
    return IssuedToken(token=plaintext, info=token_info(row, settings, now, channel_open=True))


@router.delete("/access/agent-tokens/{token_id}", response_model=RevokedToken)
async def revoke_agent_token(
    token_id: str,
    session: AsyncSession = Depends(session_dep),
    settings: Settings = Depends(settings_dep),
    actor: str = Depends(actor_dep),
) -> RevokedToken:
    row = await session.get(AgentTokenRow, token_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Unknown agent token.")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
        row.revoked_by = actor
        await session.commit()
        log.info("agent_token.revoked", token_id=token_id, actor=actor)
    state = await agent_access.resolve(session, settings)
    return RevokedToken(info=token_info(row, settings, channel_open=state.enabled))


@router.get("/access/agent-access", response_model=AgentAccessSetting)
async def get_agent_access(
    session: AsyncSession = Depends(session_dep), settings: Settings = Depends(settings_dep)
) -> AgentAccessSetting:
    """Whether the agent channel is on, where that comes from, the agent auth mode, and what the
    service token may reach."""
    return await _setting(session, settings)


@router.put("/access/agent-access", response_model=AgentAccessSetting)
async def put_agent_access(
    body: AgentAccessUpdate,
    session: AsyncSession = Depends(session_dep),
    settings: Settings = Depends(settings_dep),
    actor: str = Depends(actor_dep),
) -> AgentAccessSetting:
    """Switch the agent channel on or off from inside Hangar (audited; takes effect at once).

    Same boundary as token management: only an operator already admitted to Hangar reaches
    this, and an agent token is never accepted here. Refused (409) when the host operator
    locked the setting with ``HANGAR_AGENT_ACCESS_LOCKED``."""
    try:
        state = await agent_access.switch(session, settings, enabled=body.enabled, actor=actor)
    except agent_access.AgentAccessLocked:
        raise HTTPException(
            status_code=409,
            detail="The host operator locked agent access (HANGAR_AGENT_ACCESS_LOCKED=true): "
            "HANGAR_AGENT_ACCESS decides and it cannot be switched in Hangar.",
        ) from None
    scope = (
        await service_token_scope.resolve(session, settings)
        if settings.agent_service_token is not None
        else None
    )
    return state.to_contract(settings, scope)


@router.put("/access/agent-access/service-token", response_model=AgentAccessSetting)
async def put_service_token_scope(
    body: ServiceTokenScopeUpdate,
    session: AsyncSession = Depends(session_dep),
    settings: Settings = Depends(settings_dep),
    actor: str = Depends(actor_dep),
) -> AgentAccessSetting:
    """Scope the service token: every connection or a chosen list, and whether it may verify
    (never fix:pr). Audited; applies on the next agent request. Same boundary as the switch: an
    agent credential is never accepted here. 409 when HANGAR_AGENT_SERVICE_TOKEN is unset; 422
    for a connection that does not exist (removing one later drops it from the scope)."""
    if settings.agent_service_token is None:
        raise HTTPException(
            status_code=409,
            detail="No service token is configured (HANGAR_AGENT_SERVICE_TOKEN), so there is "
            "nothing to scope.",
        )
    ids: list[str] | None = None
    if not body.all_connections:
        ids = list(dict.fromkeys(body.connection_ids))
        for cid in ids:
            if await repo_store.get_connection_row(session, cid) is None:
                raise HTTPException(status_code=422, detail=f"Unknown connection '{cid}'.")
    elif body.connection_ids:
        raise HTTPException(
            status_code=422,
            detail="Name connections only when all_connections is false.",
        )
    try:
        await service_token_scope.store(
            session, settings, connection_ids=ids, verify=body.verify, actor=actor
        )
    except service_token_scope.ServiceTokenVerifyLocked:
        raise HTTPException(
            status_code=409,
            detail={
                "code": service_token_scope.VERIFY_LOCKED_CODE,
                "message": "The host operator locked verify for the service token "
                "(HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED=true): HANGAR_AGENT_SERVICE_TOKEN_VERIFY="
                f"{str(settings.agent_service_token_verify).lower()} decides and it cannot be "
                "changed in Hangar. Send that value for verify to change only the connections.",
            },
        ) from None
    return await _setting(session, settings)
