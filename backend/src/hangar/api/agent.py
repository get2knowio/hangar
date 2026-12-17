"""The agent HTTP surface behind the MCP stdio adapter (spec 008).

Six endpoints, all under ``/api/v1/agent/`` — the one prefix where the access middleware
accepts an agent token, and where it requires one. Every endpoint re-checks the token's scope
and repo inventory itself (defence in depth: the middleware authenticates, these authorize).
This is not a general API proxy: nothing here exposes another Hangar route.
"""

from __future__ import annotations

from datetime import UTC

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.agent_contract import (
    DEFAULT_PAGE,
    MAX_PAGE,
    TOOL_SCOPES,
    AgentErrorCode,
    AgentScope,
    AgentWhoami,
    ConnectionScope,
    CredentialState,
    FindingsPage,
    FixPlan,
    FixPrResult,
    OpenFixPrBody,
    RepoRef,
    ResolveBody,
    ResolveResult,
    Verification,
    VerifyBody,
)
from hangar.api.deps import session_dep
from hangar.auth.agent_tokens import AgentPrincipal, agent_http_error
from hangar.config import get_settings
from hangar.persistence import repositories as repo_store
from hangar.services import agent_findings, agent_fix_pr, verification
from hangar.services import connections as conn_service

router = APIRouter(prefix="/agent", tags=["agent"])


def principal_dep(request: Request) -> AgentPrincipal:
    principal = getattr(request.state, "agent", None)
    if not isinstance(principal, AgentPrincipal):  # unreachable behind the middleware
        raise agent_http_error(
            401,
            AgentErrorCode.invalid_token,
            "No agent token was authenticated.",
            "Send the agent token as 'Authorization: Bearer hgr_…'.",
        )
    return principal


def _require(principal: AgentPrincipal, scope: AgentScope) -> None:
    if not principal.has(scope):
        raise agent_http_error(
            403,
            AgentErrorCode.missing_scope,
            f"This agent token lacks the '{scope.value}' scope.",
            f"Ask the operator to issue a token with the '{scope.value}' scope.",
        )


def require_read(principal: AgentPrincipal = Depends(principal_dep)) -> AgentPrincipal:
    _require(principal, AgentScope.findings_read)
    return principal


def require_verify(principal: AgentPrincipal = Depends(principal_dep)) -> AgentPrincipal:
    _require(principal, AgentScope.verify)
    return principal


def require_fix_pr(principal: AgentPrincipal = Depends(principal_dep)) -> AgentPrincipal:
    """The write scope, honoured only while HANGAR_AGENT_FIX_PR is on (checked every call)."""
    _require(principal, AgentScope.fix_pr)
    if not get_settings().agent_fix_pr:
        raise agent_fix_pr.disabled_error()
    return principal


def _tool_allowed(principal: AgentPrincipal, scope: AgentScope) -> bool:
    if scope is AgentScope.fix_pr and not get_settings().agent_fix_pr:
        return False
    return principal.has(scope)


@router.get("/whoami", response_model=AgentWhoami)
async def whoami(
    principal: AgentPrincipal = Depends(principal_dep),
    session: AsyncSession = Depends(session_dep),
) -> AgentWhoami:
    connections = []
    for cid in principal.connection_ids:
        row = await repo_store.get_connection_row(session, cid)
        if row is not None:
            # The same secret-free state the operator's connection card shows (#210), so an
            # agent can tell "the provider refuses Hangar's credential" from "nothing to fix".
            status = conn_service.credential_status(row)
            rejected_at = row.credential_rejected_at if status == "rejected" else None
            if rejected_at is not None and rejected_at.tzinfo is None:
                rejected_at = rejected_at.replace(tzinfo=UTC)  # SQLite drops the zone; UTC
            connections.append(
                ConnectionScope(
                    connection_id=row.id,
                    connection_label=row.label,
                    provider=row.provider_type,
                    simulated=bool(row.is_demo),
                    credential_status=CredentialState(status),
                    credential_rejected_at=rejected_at,
                )
            )
    return AgentWhoami(
        token_id=principal.token_id,
        token_name=principal.token_name,
        scopes=sorted(principal.scopes),
        connections=connections,
        repos=(
            [RepoRef(connection_id=c, repo_id=r) for c, r in sorted(principal.repos)]
            if principal.repos is not None
            else None
        ),
        expires_at=principal.expires_at,
        tools=[t for t, scope in TOOL_SCOPES.items() if _tool_allowed(principal, scope)],
    )


@router.post("/resolve", response_model=ResolveResult)
async def resolve(
    body: ResolveBody,
    principal: AgentPrincipal = Depends(require_read),
    session: AsyncSession = Depends(session_dep),
) -> ResolveResult:
    return await agent_findings.resolve_remote(
        session, principal, body.remote_url, body.connection_id
    )


@router.get("/repos/{connection_id}/{repo_id}/findings", response_model=FindingsPage)
async def findings(
    connection_id: str,
    repo_id: str,
    determinations: str | None = Query(default=None, max_length=200),
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=DEFAULT_PAGE, ge=1, le=MAX_PAGE),
    principal: AgentPrincipal = Depends(require_read),
    session: AsyncSession = Depends(session_dep),
) -> FindingsPage:
    return await agent_findings.list_findings(
        session,
        principal,
        connection_id,
        repo_id,
        determinations=determinations,
        cursor=cursor,
        limit=limit,
    )


@router.get("/repos/{connection_id}/{repo_id}/checks/{check_id}/plan", response_model=FixPlan)
async def plan(
    connection_id: str,
    repo_id: str,
    check_id: str,
    evaluation_id: str = Query(min_length=1, max_length=64),
    principal: AgentPrincipal = Depends(require_read),
    session: AsyncSession = Depends(session_dep),
) -> FixPlan:
    return await agent_findings.fix_plan(
        session, principal, connection_id, repo_id, check_id, evaluation_id
    )


@router.post(
    "/repos/{connection_id}/{repo_id}/verifications",
    response_model=Verification,
    status_code=202,
)
async def request_verification(
    connection_id: str,
    repo_id: str,
    body: VerifyBody,
    background: BackgroundTasks,
    principal: AgentPrincipal = Depends(require_verify),
    session: AsyncSession = Depends(session_dep),
) -> Verification:
    row = await verification.request_verification(
        session, principal, connection_id, repo_id, body.check_ids, body.expected_revision
    )
    result = await verification.to_contract(session, row)
    # The read runs after the response is sent; the agent polls the id.
    background.add_task(verification.run_verification, row.id)
    return result


@router.get("/verifications/{verification_id}", response_model=Verification)
async def get_verification(
    verification_id: str,
    principal: AgentPrincipal = Depends(require_verify),
    session: AsyncSession = Depends(session_dep),
) -> Verification:
    row = await verification.get_verification(session, principal, verification_id)
    return await verification.to_contract(session, row)


@router.post(
    "/repos/{connection_id}/{repo_id}/checks/{check_id}/fix-pr", response_model=FixPrResult
)
async def open_fix_pr(
    connection_id: str,
    repo_id: str,
    check_id: str,
    body: OpenFixPrBody,
    principal: AgentPrincipal = Depends(require_fix_pr),
    session: AsyncSession = Depends(session_dep),
) -> FixPrResult:
    """Open the pull request a plan_id approved, through the operator's remediation path
    (spec 012). Never a push, merge or settings change."""
    return await agent_fix_pr.open_fix_pr(
        session, principal, connection_id, repo_id, check_id, body.plan_id
    )
