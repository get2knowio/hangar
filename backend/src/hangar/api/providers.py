"""Providers & access endpoints (FR-021–FR-032)."""

from __future__ import annotations

from datetime import UTC

import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.api.deps import actor_dep, session_dep, settings_dep
from hangar.config import Settings
from hangar.domain.models import ProviderConnection
from hangar.persistence import repositories as repo_store
from hangar.persistence.models import ConnectionRow
from hangar.providers.base import ProviderCredentialRejected, provider_name
from hangar.providers.github.adapter import github_app_delete_url
from hangar.providers.github.app_flow import (
    RemoveConnectionResult,
    remove_github_app_connection,
)
from hangar.providers.qualification import PATHS, path_for, unavailable_capabilities
from hangar.providers.registry import provider_for
from hangar.services import connections as conn_service
from hangar.services.freshness import connection_freshness, coverage
from hangar.services.sync import format_relative

router = APIRouter(tags=["providers"])
log = structlog.get_logger(__name__)


async def _connection_card(
    session: AsyncSession,
    conn: ProviderConnection,
    repo_count: int,
    row: ConnectionRow | None = None,
    cov: dict | None = None,
) -> dict:
    if row is None:
        row = await repo_store.get_connection_row(session, conn.id)
    status = conn_service.credential_status(row) if row is not None else "missing"
    rejected_at = row.credential_rejected_at if row is not None else None
    if rejected_at is not None and rejected_at.tzinfo is None:
        rejected_at = rejected_at.replace(tzinfo=UTC)  # SQLite drops the zone; it is UTC
    if cov is None:
        cov = coverage(
            (at, err)
            for cid, at, err in await repo_store.repo_freshness_rows(session, conn.id)
            if cid == conn.id
        )
    return {
        "id": conn.id,
        "label": conn.label,
        "type": provider_name(conn.provider_type),
        # Raw provider type + credential presence let the add-connection form offer to
        # reuse an existing same-provider credential (so a PAT isn't re-pasted per org).
        "provider_type": conn.provider_type,
        "has_credential": conn.has_credential,
        # Demo fixtures are labeled, never presented as live (spec 003, #205), and the
        # credential state is named so a missing/unreadable credential is visible, not a
        # silently empty connection.
        "demo": conn.is_demo,
        "credential_status": status,
        # When the provider was first seen refusing the credential (#210); null unless the
        # status is `rejected`. Never the provider's error body.
        "credential_rejected_at": (
            rejected_at.isoformat() if status == "rejected" and rejected_at else None
        ),
        "scope": conn.scope,
        "auth_mode": conn.auth_mode,
        "repos": repo_count,
        "writes": conn.writes,
        "write_label": "Read + write" if conn.writes else "Read-only",
        "remediation": "API + PR + deep-link" if conn.writes else "Deep-link only",
        # Browser host this connection targets (github.com, or a GHES/GHEC enterprise host).
        # Structured field so the SPA can show/seed it without parsing the label.
        "base_url": conn.base_url,
        "synced": format_relative(conn.last_sync_at),
        # Machine-readable companion to `synced`: the SPA polls this after a manual refresh
        # to detect the new snapshot landing, rather than parsing the display string or
        # guessing with a fixed timer (Constitution VII — structured field, not display text).
        "last_sync_at": conn.last_sync_at.isoformat() if conn.last_sync_at else None,
        # None ⇒ watching all repos; [] ⇒ none; a list ⇒ the operator's explicit selection.
        "repo_allowlist": conn.repo_allowlist,
        # Spec 013: the selection as a structured value (never inferred from the list's
        # truthiness), what the connection can and cannot do, and which advertised path it
        # was made through with whether that path has a recorded real run.
        "selection": conn_service.selection_of(conn.repo_allowlist),
        "capabilities": sorted(c.value for c in conn.granted_capabilities),
        "unavailable_capabilities": unavailable_capabilities(conn),
        "connection_path": path.id if (path := path_for(conn)) else None,
        "path_verified_live": bool(path and path.live_verified),
        # Spec 006: last attempt (with its outcome), last success and coverage, separately.
        # `last_sync_at` above is the last success; `last_success_at` names it explicitly.
        **connection_freshness(conn, cov),
    }


@router.get("/providers")
async def list_providers(
    session: AsyncSession = Depends(session_dep),
    settings: Settings = Depends(settings_dep),
) -> dict:
    conns = await repo_store.list_connections(session)
    # One query for all repo counts grouped by connection, instead of N per-card queries.
    counts = await repo_store.repo_counts_by_connection(session)
    rows = {r.id: r for r in (await session.execute(select(ConnectionRow))).scalars().all()}
    # One query for every repo's freshness inputs, grouped here (no per-card query).
    fresh_rows: dict[str, list] = {}
    for cid, at, err in await repo_store.repo_freshness_rows(session):
        fresh_rows.setdefault(cid, []).append((at, err))
    cards = [
        await _connection_card(
            session,
            c,
            counts.get(c.id, 0),
            rows.get(c.id),
            coverage(fresh_rows.get(c.id, [])),
        )
        for c in conns
    ]
    # Stored GitHub App registrations (per host) — surfaced so the add-connection UI can note
    # that connecting reuses an already-registered App. Non-secret fields only; the delete link
    # points the operator at GitHub's own delete UI (used when removing the App's last org).
    registrations = await repo_store.list_app_registrations(session)
    return {
        "access": {
            "mode": settings.access_mode.value if settings.access_mode else "disabled",
            "user_header": settings.forward_auth_user_header,
            "allowed_user": settings.forward_auth_allowed_user,
            "fail_closed": True,
        },
        "connections": cards,
        # Spec 013: every advertised way to connect, qualified independently. A path is
        # live-verified only when a real read-only run is recorded (none is yet).
        "connection_paths": [
            {
                "id": p.id,
                "label": p.label,
                "provider_type": p.provider_type,
                "hermetic_tests": list(p.hermetic_tests),
                "live_verified": p.live_verified,
                "note": p.note,
            }
            for p in PATHS
        ],
        "app_registrations": [
            {
                "base_url": r.base_url,
                "slug": r.slug,
                "app_id": r.app_id,
                "delete_app_url": github_app_delete_url(r.base_url, r.slug),
            }
            for r in registrations
        ],
    }


class NewConnection(BaseModel):
    provider_type: str
    label: str
    scope: str
    auth_mode: str | None = None
    # For a GitHub App connection: the App private-key PEM. For PAT/Gitea: the token.
    credential: str | None = None
    # Reuse another connection's stored credential instead of pasting one again (e.g. one
    # PAT across several orgs). Must reference an existing same-provider connection that
    # holds a credential; ignored when `credential` is provided directly.
    copy_credential_from: str | None = None
    # GitHub App identity (omit for a PAT/token connection).
    app_id: str | None = None
    installation_id: int | None = None
    # Optional per-connection inbound-webhook HMAC secret (else the global secret applies).
    webhook_secret: str | None = None
    # Optional owner (org/user) override; defaults to the label suffix.
    owner: str | None = None
    # Optional provider browser host (github.com by default). Set to an enterprise host to
    # watch a GHES instance (https://ghe.example.com) or GHEC data-residency tenant
    # (https://acme.ghe.com); the adapter derives the API host from it.
    base_url: str | None = None
    # Optional repo allowlist (repo names). Omit/null ⇒ watch every repo the credential
    # can see; [] ⇒ watch none; a list scopes the connection's fleet to exactly those repos.
    repo_allowlist: list[str] | None = None
    # Least-privilege default: a connection is read-only unless the operator declares
    # the credential is writable (FR-026/FR-018).
    writable: bool = False


@router.post("/providers", status_code=201)
async def add_provider(
    body: NewConnection, session: AsyncSession = Depends(session_dep)
) -> dict:
    # Resolve a credential reused from another connection (so a PAT isn't re-pasted per
    # org). An explicitly-provided credential always wins.
    credential = body.credential
    if not credential and body.copy_credential_from:
        try:
            credential = await conn_service.credential_for_reuse(
                session, body.copy_credential_from, body.provider_type
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        conn = await conn_service.add_connection(
            session,
            provider_type=body.provider_type,
            label=body.label,
            scope=body.scope,
            auth_mode=body.auth_mode or "",
            credential=credential,
            writable=body.writable,
            app_id=body.app_id,
            installation_id=body.installation_id,
            webhook_secret=body.webhook_secret,
            owner=body.owner,
            repo_allowlist=body.repo_allowlist,
            base_url=body.base_url,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    repos = await repo_store.list_repos(session, conn.id)
    return await _connection_card(session, conn, len(repos))


class CredentialUpdate(BaseModel):
    # Replace the connection's token / App private key.
    credential: str | None = None
    # Replace the per-connection inbound-webhook HMAC secret.
    webhook_secret: str | None = None
    # Clear the per-connection webhook secret (the global HANGAR_WEBHOOK_SECRET then applies).
    clear_webhook_secret: bool = False


@router.put("/providers/{connection_id}/credential")
async def replace_connection_credential(
    connection_id: str,
    body: CredentialUpdate,
    session: AsyncSession = Depends(session_dep),
    actor: str = Depends(actor_dep),
) -> dict:
    """Replace a live connection's credential and/or replace or clear its webhook secret.

    Replacement and revocation inside Hangar (spec 003 FR-020): the response is the
    connection card, which never carries a secret. 400 for a demo fixture or an empty body;
    409 when no usable encryption key is configured (nothing is written).
    """
    try:
        row = await conn_service.replace_credential(
            session,
            connection_id,
            credential=body.credential,
            webhook_secret=body.webhook_secret,
            clear_webhook_secret=body.clear_webhook_secret,
            actor=actor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="unknown connection")
    repos = await repo_store.list_repos(session, connection_id)
    return await _connection_card(session, row.to_domain(), len(repos), row)


@router.get("/providers/{connection_id}/repos")
async def list_connection_repos(
    connection_id: str, session: AsyncSession = Depends(session_dep)
) -> dict:
    """List every repo the connection's credential can see, plus the current selection.

    This is an explicit management action (operator opened the repo picker), so unlike the
    dashboard read paths it makes a live provider call to enumerate candidates. The current
    allowlist (``None`` ⇒ watching all) is returned so the UI can pre-check the selection.
    """
    row = await repo_store.get_connection_row(session, connection_id)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown connection")
    credential_used = row.credential_ciphertext
    connection = conn_service.attach_credential(row.to_domain(), row)
    provider = provider_for(connection)
    try:
        listings = await provider.list_repo_listings(connection)
    except ProviderCredentialRejected as exc:
        # The provider refused the credential itself: record it on the connection (#210) and
        # say so, still without echoing the provider's error.
        log.warning("providers.list_repos_rejected", connection=connection_id, error=str(exc))
        await conn_service.record_credential_verdict(
            session,
            connection_id,
            rejected=True,
            credential_used=credential_used,
            detected_by="repo listing",
        )
        await session.commit()
        raise HTTPException(
            status_code=502,
            detail=(
                "The provider rejected this connection's credential (expired, revoked or "
                "uninstalled). Replace the credential or reconnect, then try again."
            ),
        ) from exc
    except Exception as exc:  # noqa: BLE001 — surface provider failure to the operator
        # Log the raw cause server-side; the response must NOT echo the exception text, which
        # can carry credential fragments, internal URLs, or token scopes (fail-closed on info).
        log.warning("providers.list_repos_failed", connection=connection_id, error=str(exc))
        raise HTTPException(
            status_code=502,
            detail=(
                "Couldn't list repositories from the provider. Check the connection's "
                "credential and scope, then try again."
            ),
        ) from exc
    # The provider listed repos with this credential: it accepts it (#210).
    await conn_service.record_credential_verdict(
        session,
        connection_id,
        rejected=False,
        credential_used=credential_used,
        detected_by="repo listing",
    )
    await session.commit()
    selected = connection.repo_allowlist
    return {
        "connection_id": connection_id,
        "owner": connection.owner,
        "available": [
            {"name": r.name, "private": r.private}
            for r in sorted(listings, key=lambda r: r.name)
        ],
        "selected": selected,
        "watching_all": selected is None,
    }


class RepoSelection(BaseModel):
    # None / omitted ⇒ watch all repos; [] ⇒ watch none; a list ⇒ exactly those repos.
    repos: list[str] | None = None


@router.put("/providers/{connection_id}/repos")
async def set_connection_repos(
    connection_id: str,
    body: RepoSelection,
    request: Request,
    background: BackgroundTasks,
    session: AsyncSession = Depends(session_dep),
) -> dict:
    """Replace the connection's repo allowlist, prune de-selected snapshots, then resync.

    Pruning runs inline so de-selected repos leave the dashboard immediately; a background
    sync then interrogates any newly-selected repos (the next scheduled poll would also
    pick them up, but this makes the change feel instant).
    """
    conn = await conn_service.set_repo_allowlist(session, connection_id, body.repos)
    if conn is None:
        raise HTTPException(status_code=404, detail="unknown connection")
    await repo_store.prune_repos_outside_allowlist(session, connection_id, conn.repo_allowlist)
    sync = getattr(request.app.state, "sync", None)
    if sync is not None:
        background.add_task(sync.sync_connection, connection_id, trigger="allowlist")
    repos = await repo_store.list_repos(session, connection_id)
    return await _connection_card(session, conn, len(repos))


class SyncAccepted(BaseModel):
    status: str = "accepted"
    # Echoed for a single-connection refresh; null for a fleet-wide refresh.
    connection_id: str | None = None


@router.post("/providers/sync", status_code=202)
async def trigger_fleet_sync(
    request: Request,
    background: BackgroundTasks,
) -> SyncAccepted:
    """Manually trigger an immediate re-interrogation of every connection (FR-033).

    Returns 202: the work runs in the background on the same path as the scheduled poll
    (no synchronous provider call on the request), so a large fleet can't stall or time out
    the request. The UI refetches the dashboard once the sync lands. A no-op when the
    scheduler isn't running (e.g. under test).
    """
    sync = getattr(request.app.state, "sync", None)
    if sync is not None:
        background.add_task(sync.sync_all, trigger="manual")
    return SyncAccepted()


@router.post("/providers/{connection_id}/sync", status_code=202)
async def trigger_connection_sync(
    connection_id: str,
    request: Request,
    background: BackgroundTasks,
    session: AsyncSession = Depends(session_dep),
) -> SyncAccepted:
    """Manually trigger an immediate re-interrogation of one connection's repos (FR-033).

    Same background path as the scheduled poll (so no synchronous provider call blocks the
    request); 404 if the connection is unknown.
    """
    row = await repo_store.get_connection_row(session, connection_id)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown connection")
    sync = getattr(request.app.state, "sync", None)
    if sync is not None:
        background.add_task(sync.sync_connection, connection_id)
    return SyncAccepted(connection_id=connection_id)


@router.delete("/providers/{connection_id}", response_model=RemoveConnectionResult)
async def remove_provider(
    connection_id: str,
    session: AsyncSession = Depends(session_dep),
    actor: str = Depends(actor_dep),
) -> RemoveConnectionResult:
    """Remove one connection (one org). For a GitHub-App connection this also uninstalls that
    org's installation on GitHub and — when it is the App's last connection — forgets the App
    and returns a deep link to finish deleting it. Repos/findings/snapshots are dropped; audit
    entries are retained. 404 if the connection is unknown."""
    row = await repo_store.get_connection_row(session, connection_id)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown connection")
    if row.provider_type == "github" and row.app_id:
        return await remove_github_app_connection(session, row, actor)
    await conn_service.remove_connection(session, connection_id)
    return RemoveConnectionResult(org=row.owner, removed=True)


@router.get("/providers/audit")
async def audit_log(
    limit: int = Query(50), session: AsyncSession = Depends(session_dep)
) -> list[dict]:
    entries = await repo_store.list_audit(session, limit)
    return [
        {
            "timestamp": format_relative(e.timestamp),
            "repo_id": e.repo_id,
            "check_label": e.check_label,
            "connection_label": e.connection_label,
            "actor": e.actor,
            "result": e.result,
            "pr_url": e.pr_url,
            "check_id": e.check_id,
            "outcome": e.outcome.value if e.outcome else None,
        }
        for e in entries
    ]
