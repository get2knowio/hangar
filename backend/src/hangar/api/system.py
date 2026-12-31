"""System endpoints: /health (unauthenticated) and /me (FR-038, Constitution VI)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.api.deps import load_fleet, session_dep, settings_dep
from hangar.config import Settings
from hangar.domain.models import ProviderConnection
from hangar.isolation import ProviderIsolatedError
from hangar.persistence import repositories as repo_store
from hangar.persistence.crypto import CredentialMissingError, KeyStatus, classify_key
from hangar.persistence.models import ConnectionRow
from hangar.providers.base import RepoProvider
from hangar.providers.registry import provider_for
from hangar.services.connections import credential_status
from hangar.services.first_run import ConnectionFacts, DeepLink, build_first_run
from hangar.services.sync import is_stale

router = APIRouter(tags=["system"])


@router.get("/health")
async def health(
    session: AsyncSession = Depends(session_dep),
    settings: Settings = Depends(settings_dep),
) -> dict:
    connections = await repo_store.list_connections(session)
    conn_state = [
        {
            "id": c.id,
            "last_sync_at": c.last_sync_at.isoformat() if c.last_sync_at else None,
            "stale": is_stale(c.last_sync_at),
            # Spec 006: the latest attempt and how it ended, separately from the last success.
            "last_attempt_at": c.last_attempt_at.isoformat() if c.last_attempt_at else None,
            "last_outcome": (c.last_attempt or {}).get("outcome"),
        }
        for c in connections
    ]
    degraded = any(s["stale"] for s in conn_state)
    return {
        "status": "degraded" if degraded else "ok",
        "access_mode": settings.access_mode.value if settings.access_mode else None,
        "connections": conn_state,
    }


@router.get("/me")
async def me(request: Request, settings: Settings = Depends(settings_dep)) -> dict:
    actor = getattr(request.state, "actor", None) or settings.operator
    return {
        "actor": actor,
        "access_mode": settings.access_mode.value if settings.access_mode else "disabled",
        "user_header": settings.forward_auth_user_header,
        # The SPA uses these in oidc mode to render the logout control / sign-in link.
        "login_url": "/auth/login",
        "logout_url": "/auth/logout",
    }


@router.get("/access")
async def access_posture(
    session: AsyncSession = Depends(session_dep),
    settings: Settings = Depends(settings_dep),
) -> dict:
    """The secret-free access posture (spec 003 FR-012) — also the support/diagnostic export.

    Behind the access middleware like every other ``/api/v1`` route. Reports which mode is
    active, who may enter, which configured restrictions the mode ignores, proxy-trust/TLS
    state and encryption-key status, and never the value of any secret.
    """
    from hangar.auth.posture import build_posture
    from hangar.services import agent_access, service_token_scope
    from hangar.services.connections import credential_counts

    agent = await agent_access.resolve(session, settings)
    scope = await service_token_scope.resolve(session, settings)
    return build_posture(settings, await credential_counts(session), agent, scope)


@router.get("/first-run")
async def first_run(
    session: AsyncSession = Depends(session_dep),
    settings: Settings = Depends(settings_dep),
) -> dict:
    """First-run guidance (spec 014, contracts/first-run-api.md).

    Derived from stored state only — the access settings, connection rows with their recorded
    sync attempts and the cached snapshots the overview reads. It never calls a provider.
    """
    ctx = await load_fleet(session, "all")
    rows = {r.id: r for r in (await session.execute(select(ConnectionRow))).scalars().all()}
    facts = [
        ConnectionFacts(c, credential_status(rows[c.id]) if c.id in rows else "missing")
        for c in ctx.connections.values()
    ]

    def deep_link_for(conn: ProviderConnection) -> DeepLink | None:
        try:
            provider: RepoProvider = provider_for(conn)
        except (CredentialMissingError, ProviderIsolatedError):
            return None
        return provider.deep_link

    can_store = classify_key(settings.secret_key) in {KeyStatus.fernet, KeyStatus.derived}
    return build_first_run(
        settings, can_store, facts, ctx.repos, ctx.policy, ctx.remediations, deep_link_for
    )
