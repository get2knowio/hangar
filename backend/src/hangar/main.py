"""Hangar application factory (T019).

Wires the fail-closed startup gate (Constitution III), structured logging, the forward-
auth middleware, the API surface, the sync scheduler lifespan, and (in production) the
built SPA as static assets. ``/health`` is also exposed at the root for the container
healthcheck.
"""

from __future__ import annotations

import logging
import secrets
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.sessions import SessionMiddleware
from starlette.routing import Route

from hangar import __version__
from hangar.api import api_router
from hangar.auth.agent_tokens import MCP_PATH
from hangar.auth.client_address import ClientAddressMiddleware
from hangar.auth.forward_auth import ForwardAuthMiddleware
from hangar.auth.oidc_routes import router as oidc_router
from hangar.config import Settings, get_settings, platform_network_summary, validate_startup
from hangar.isolation import SETTING as ISOLATION_SETTING
from hangar.isolation import ProviderIsolationMiddleware
from hangar.logging_redaction import redact_processor
from hangar.mcp.http import McpEndpoint, create_session_manager
from hangar.persistence.crypto import CredentialEncryptionError, CredentialMissingError
from hangar.persistence.db import (
    DatabaseUnavailableError,
    SchemaMigrationError,
    apply_migrations,
    get_sessionmaker,
)
from hangar.services import webhooks
from hangar.services.sync import SyncService

log = structlog.get_logger(__name__)


def _configure_logging() -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=logging.INFO)
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            # Before rendering: replace any configured secret / decrypted credential (FR-023).
            redact_processor,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    # Fail-closed gate — raises StartupError if access mode unset / unsafe bind (FR-029/030).
    warnings = validate_startup(settings)
    for w in warnings:
        log.warning("startup.warning", message=w)
    # Platform mode: what 'local' and the Host check resolved to, read once at startup.
    platform_network = platform_network_summary(settings)
    if platform_network is not None:
        log.info("agent.platform_network", **platform_network)

    await _migrate_or_refuse()
    # Key replacement: re-encrypt stored secrets under the current key when a previous key
    # is configured (counts only are logged).
    from hangar.auth.posture import agent_warnings
    from hangar.persistence.rotation import rotate_stored_secrets
    from hangar.services import agent_access, service_token_scope
    from hangar.services.connections import credential_counts

    async with get_sessionmaker()() as session:
        await rotate_stored_secrets(session)
        unreadable = (await credential_counts(session))["unreadable"]
        # The agent channel's state may have been switched in Hangar, so its warnings can only
        # be logged once the database is readable (the pre-migration gate leaves them out).
        agent = await agent_access.resolve(session, settings)
        locked_conflict = await agent_access.locked_conflict(session, settings)
        service_scope = await service_token_scope.resolve(session, settings)
    if locked_conflict:
        log.warning("startup.warning", message=locked_conflict)
    for agent_warning in agent_warnings(settings, agent, service_scope):
        log.warning("startup.warning", message=agent_warning["message"])
    if unreadable:
        # Wrong or missing key after a restore (spec 007): say so at startup, not at first use.
        log.warning(
            "startup.credentials_unreadable",
            count=unreadable,
            action=(
                "stored credentials do not decrypt with HANGAR_SECRET_KEY: start with the key "
                "the backup was taken under (or set it as HANGAR_SECRET_KEY_PREVIOUS), or "
                "replace the credentials; nothing has been changed"
            ),
        )
    # Spec 011: a bulk run left executing belongs to a process that is gone — mark it
    # interrupted (the operator resumes it explicitly; nothing restarts on its own).
    from hangar.services import fleet_remediation

    interrupted = await fleet_remediation.recover_interrupted()
    if interrupted:
        log.warning("startup.bulk_runs_interrupted", count=interrupted)
    sync = SyncService()
    await sync.ensure_seed()
    app.state.sync = sync
    if settings.isolate_providers:
        log.warning(
            "startup.provider_isolation",
            action=(
                f"{ISOLATION_SETTING}=true: live connections will not contact their providers "
                "and the background poller is not started (restore drill)"
            ),
        )
    elif not _is_testing():
        sync.start()
    mode = settings.access_mode
    log.info(
        "hangar.started",
        access_mode=mode.value if mode else None,
        host=settings.host,
    )
    try:
        # The MCP endpoint's task group (spec 016) lives exactly as long as the app.
        async with app.state.mcp_manager.run():
            yield
    finally:
        sync.shutdown()
        # A redeploy behaves like a crash for an executing bulk run: cancel it and record it
        # interrupted, so the next start offers an explicit resume.
        await fleet_remediation.shutdown()
        log.info("hangar.stopped")


async def _migrate_or_refuse() -> None:
    """Run the startup migration; on failure log a named signal with retry advice, re-raise.

    Re-raising makes uvicorn exit non-zero, so a container never serves an unreachable or
    half-migrated database (spec 007 FR-010, contracts/startup-signals.md).
    """
    try:
        await apply_migrations()
    except DatabaseUnavailableError as exc:
        log.error(
            "startup.database_unavailable",
            reason=str(exc),
            action=(
                "nothing was changed. Check the volume is mounted and writable, no other "
                "process holds the database, and (Postgres) the server is reachable, then "
                "start again"
            ),
        )
        raise
    except SchemaMigrationError as exc:
        log.error(
            "startup.migration_failed",
            reason=str(exc),
            action=(
                "the database was left as it was before this start. Fix the cause and start "
                "again, or roll back: restore the pre-upgrade backup and start the previous "
                "image (docs/operations/upgrade-rollback.md)"
            ),
        )
        raise


def _is_testing() -> bool:
    return "pytest" in sys.modules


def create_app() -> FastAPI:
    _configure_logging()
    settings = get_settings()

    app = FastAPI(
        title="Hangar Fleet Control Plane API",
        version=__version__,
        lifespan=lifespan,
    )

    # Middleware are applied inner→outer in this add order; the access-control check is the
    # innermost security boundary (Constitution III). SessionMiddleware must wrap it so
    # request.session exists for the oidc branch; CORS wraps both so even a 401 carries
    # CORS headers for the dev SPA.
    if settings.isolate_providers:
        # Innermost: the access boundary still decides first; this only refuses further.
        app.add_middleware(ProviderIsolationMiddleware)
    app.add_middleware(ForwardAuthMiddleware, settings=settings)
    app.add_middleware(
        SessionMiddleware,
        # A real secret is required only in oidc mode (enforced by validate_startup); the
        # ephemeral fallback keeps non-oidc modes (which never write a session) working.
        # No fallback to HANGAR_SECRET_KEY (spec 003): the session and encryption keys rotate
        # independently.
        secret_key=settings.effective_session_secret or secrets.token_urlsafe(32),
        session_cookie=settings.session_cookie_name,
        max_age=settings.session_max_age_seconds,
        same_site="lax",
        https_only=settings.session_cookie_secure,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        # Scope to the verbs/headers the SPA actually sends rather than a wildcard — with
        # credentialed CORS the surface should be explicit, not "*".
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Accept", "Content-Type"],
        # Cookie-based OIDC sessions require credentialed CORS (origins stay an explicit list).
        allow_credentials=True,
    )
    # Outermost: record the direct peer for trust decisions, then take the client address and
    # scheme from X-Forwarded-* only when that peer is in HANGAR_FORWARDED_ALLOW_IPS.
    app.add_middleware(ClientAddressMiddleware, forwarded_allow_ips=settings.forwarded_allow_ips)

    # Credential failures are operator-actionable states, not server errors: no usable key,
    # unreadable ciphertext, or a live connection with no credential. 409 with a message that
    # names the variable/action and never a secret (spec 003 FR-015/FR-022).
    @app.exception_handler(CredentialEncryptionError)
    async def _credential_encryption(_: Request, exc: CredentialEncryptionError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    # A validation error names WHERE and WHAT, never the value: pydantic's ``input`` (for a
    # missing field it is the whole request body) and ``ctx`` would echo a private key, token
    # or password straight back into the response and into whatever logs it (PR #300 review).
    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        detail = [
            {"type": e.get("type"), "loc": list(e.get("loc", ())), "msg": e.get("msg")}
            for e in exc.errors()
        ]
        return JSONResponse({"detail": detail}, status_code=422)

    @app.exception_handler(CredentialMissingError)
    async def _credential_missing(_: Request, exc: CredentialMissingError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    app.include_router(api_router)
    # The /auth/* OIDC routes MUST be registered before _mount_spa's greedy catch-all, or the
    # SPA fallback would swallow them and serve index.html instead of running the flow.
    app.include_router(oidc_router)

    # The MCP endpoint (spec 016): the exact path /mcp, any method (the endpoint answers 405 to
    # all but POST), registered BEFORE _mount_spa's greedy catch-all so it is never served
    # index.html. ForwardAuthMiddleware admits it only on the agent branch, with a valid token.
    manager = create_session_manager()
    app.state.mcp_manager = manager
    app.router.routes.append(Route(MCP_PATH, endpoint=McpEndpoint(manager)))

    @app.get("/health", tags=["system"])
    async def root_health() -> dict:
        return {"status": "ok"}

    @app.post("/api/v1/webhooks/{connection_id}")
    async def receive_webhook(connection_id: str, request: Request) -> JSONResponse:
        # The webhook is authenticated by its HMAC signature, not the proxy identity —
        # providers POST directly (not through the forward-auth proxy). It is therefore
        # exempted from ForwardAuthMiddleware (see _PUBLIC_PATHS). Verification + parsing
        # are delegated to the connection's provider adapter (the only platform seam), and
        # the receiver fails closed when no secret is configured (FR-033).
        from hangar.persistence import repositories as repo_store
        from hangar.providers.registry import get_provider
        from hangar.services.connections import webhook_secret_for

        async with get_sessionmaker()() as session:
            conn_row = await repo_store.get_connection_row(session, connection_id)
            if conn_row is None:
                return JSONResponse(
                    {"accepted": False, "reason": "unknown connection"}, status_code=404
                )
            try:
                secret = webhook_secret_for(conn_row)
            except CredentialEncryptionError:
                # Unreadable per-connection secret: refuse, never fall back to the global
                # secret the operator overrode for this connection (spec 003 FR-021).
                log.warning("webhook.secret_unreadable", connection=connection_id)
                return JSONResponse(
                    {"accepted": False, "reason": "webhook secret unreadable"},
                    status_code=503,
                )
            if not secret:
                return JSONResponse(
                    {"accepted": False, "reason": "webhooks not configured (no secret set)"},
                    status_code=503,
                )
            provider = get_provider(conn_row.provider_type)
            body = await request.body()
            if not provider.verify_webhook(request.headers, body, secret):
                return JSONResponse(
                    {"accepted": False, "reason": "invalid signature"}, status_code=401
                )
            event = provider.parse_webhook(request.headers, body)
            updated = (
                await webhooks.apply_event(session, event, connection_id)
                if event is not None
                else False
            )
        return JSONResponse({"accepted": True, "updated": updated})

    _mount_spa(app, settings)
    return app


def _mount_spa(app: FastAPI, settings: Settings) -> None:
    """Serve the built SPA at / in the single-stack deployment (Constitution V).

    Unknown non-API paths fall back to index.html so client-side routes (/scorecard,
    /repos/:id, …) resolve. No-op when HANGAR_STATIC_DIR is unset or missing.
    """
    import os

    static_dir = settings.static_dir
    if not static_dir or not os.path.isdir(static_dir):
        return

    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    assets = os.path.join(static_dir, "assets")
    if os.path.isdir(assets):
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    index = os.path.join(static_dir, "index.html")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str) -> FileResponse:
        return FileResponse(safe_static_file(static_dir, full_path) or index)

    log.info("spa.mounted", static_dir=static_dir)


def safe_static_file(static_dir: str, full_path: str) -> str | None:
    """Resolve ``full_path`` to a real file confined within ``static_dir``.

    Returns the absolute path only when it is an existing file at or below
    ``static_dir``; returns None for traversal attempts (``..`` segments, which
    Starlette's path converter passes through un-normalized) or non-files, so the
    caller falls back to index.html. Prevents arbitrary-file-read via the SPA route.
    """
    import os

    root = os.path.realpath(static_dir)
    candidate = os.path.realpath(os.path.join(static_dir, full_path))
    contained = candidate == root or candidate.startswith(root + os.sep)
    if full_path and contained and os.path.isfile(candidate):
        return candidate
    return None


app = create_app()
