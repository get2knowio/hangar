"""Access-control middleware (Constitution III — NON-NEGOTIABLE; FR-027/FR-028/FR-030).

Dispatches on the configured access mode and stashes the resolved identity on
``request.state.actor`` for the audit log:

- ``forward-auth``: the operator identity arrives in a configurable header
  (``HANGAR_FORWARD_AUTH_USER_HEADER``, default ``Remote-User``) injected by the reverse
  proxy. That header is trusted **only** when the request's immediate peer is inside
  ``HANGAR_TRUSTED_PROXY_CIDR`` and/or carries the shared ``HANGAR_TRUSTED_PROXY_SECRET`` — a
  forged header on a direct request is rejected (SC-007). ``HANGAR_FORWARD_AUTH_ALLOWED_USER``
  (required at startup) pins the single identity admitted.
- ``oidc``: app-native login. The identity lives in a signed session cookie established by
  the ``/auth/callback`` after a validated OIDC sign-in; no valid, unexpired session whose
  identity still passes the allowlist yields 401.
- ``disabled``: every request is admitted and audited as ``HANGAR_OPERATOR``.
"""

from __future__ import annotations

import hmac
import ipaddress
import time

import structlog
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.middleware.base import (
    BaseHTTPMiddleware,
    RequestResponseEndpoint,
)
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

from hangar.agent_contract import AgentErrorCode
from hangar.auth.agent_tokens import (
    SERVICE_TOKEN_ID,
    AgentPrincipal,
    agent_error_response,
    auth_failure_limiter,
    authenticate,
    bearer_token,
    invalid_token_action,
    is_agent_path,
    limiter,
)
from hangar.auth.client_address import client_address, direct_peer
from hangar.auth.oidc import session_valid
from hangar.auth.platform_peers import (
    is_agent_path_alias,
    refuse_outside_platform,
    route_as_unknown_path,
)
from hangar.config import AccessMode, Settings

log = structlog.get_logger(__name__)

# Paths reachable without a proxy identity.
#  - liveness probes (no data)
#  - inbound provider webhooks: authenticated by their HMAC signature, not the proxy
#    identity, since providers POST directly rather than through the forward-auth proxy.
_PUBLIC_PATHS = {"/health", "/api/v1/health", "/docs", "/openapi.json", "/redoc"}
#  - /auth/*: the OIDC browser-redirect + pre-login probe endpoints, reachable before a
#    session exists (the flow that establishes the session). They guard themselves.
_PUBLIC_PREFIXES = ("/api/v1/webhooks/", "/auth/")


def _peer_trusted(request: Request, settings: Settings) -> bool:
    if settings.trusted_proxy_secret:
        provided = request.headers.get("X-Hangar-Proxy-Secret")
        # Constant-time compare — this secret is the bearer credential that lets a peer
        # inject an identity header; a plain == would leak it via response timing.
        if provided and hmac.compare_digest(provided, settings.trusted_proxy_secret):
            return True
    nets = settings.trusted_proxy_networks
    if not nets:
        return False
    # The DIRECT peer — the machine holding the connection — never the X-Forwarded-For client:
    # that header is client-writable, and behind the proxy the client is never the proxy.
    client = direct_peer(request)
    if not client:
        return False
    try:
        ip = ipaddress.ip_address(client)
    except ValueError:
        return False
    return any(ip in net for net in nets)


class ForwardAuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        super().__init__(app)
        self.settings = settings

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path
        if (
            path in _PUBLIC_PATHS
            or path == "/"
            or path.startswith("/assets/")
            or path.startswith(_PUBLIC_PREFIXES)
        ):
            return await call_next(request)

        if is_agent_path(path) or is_agent_path_alias(path):
            if refuse_outside_platform(request, self.settings):
                # Platform mode, not the platform: the path does not exist for this caller.
                # Route it to a path no route serves and let the operator branch below answer,
                # so the reply is exactly an unknown path's — before the agent branch's proxy
                # checks, throttle, switch read or token comparison (auth/platform_peers.py).
                # Logs below keep naming the path that was asked for.
                route_as_unknown_path(request)
            elif is_agent_path(path):
                # The opt-in agent channel: /api/v1/agent/ (spec 008) and the MCP endpoint /mcp
                # (spec 016). Same boundary, one narrow branch: an agent token is required on
                # every request here and is honoured nowhere else.
                return await self._dispatch_agent(request, call_next)

        mode = self.settings.access_mode

        if mode is AccessMode.disabled:
            request.state.actor = self.settings.operator
            request.state.access_mode = AccessMode.disabled.value
            return await call_next(request)

        if mode is AccessMode.oidc:
            # App-native login: the identity lives in the signed session cookie (set by the
            # /auth/callback after a validated OIDC login). No valid session ⇒ 401, and the
            # SPA renders its login screen. request.session is provided by SessionMiddleware.
            # Every request re-checks: an expiry is REQUIRED (a cookie without one never
            # expires) and the stored identity must still pass the CURRENT allowlist, so
            # removing someone from it revokes their session on the next request (spec 003).
            session = request.session
            if not session_valid(session, self.settings, time.time()):
                session.clear()
                return JSONResponse({"detail": "authentication required"}, status_code=401)
            request.state.actor = session["actor"]
            request.state.access_mode = AccessMode.oidc.value
            return await call_next(request)

        # forward-auth: trust the identity header only from the proxy.
        if not _peer_trusted(request, self.settings):
            log.warning(
                "auth.untrusted_peer",
                path=path,
                peer=direct_peer(request),
                client=client_address(request),
            )
            return JSONResponse(
                {"detail": "identity header not trusted from this source"}, status_code=403
            )

        identity = request.headers.get(self.settings.forward_auth_user_header)
        if not identity:
            return JSONResponse({"detail": "missing forward-auth identity header"}, status_code=401)

        # Who may enter: the one configured identity. The startup gate refuses forward-auth
        # without it; an empty value here therefore never means "anyone" (spec 003).
        allowed = self.settings.forward_auth_allowed_users_list
        if identity.strip() not in allowed:
            log.warning("auth.identity_not_permitted", path=path)
            return JSONResponse({"detail": "identity not permitted"}, status_code=403)

        request.state.actor = identity
        request.state.access_mode = AccessMode.forward_auth.value
        return await call_next(request)

    async def _dispatch_agent(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        """Admit an agent request only with a valid token, under the active mode's rules.

        - platform mode (``HANGAR_AGENT_AUTH=platform``): a request that is not the
          platform's never gets here — :meth:`dispatch` answers it as an unknown path
          (``auth/platform_peers.py``).
        - forward-auth's proxy checks run first and read only the request, so an untrusted peer
          costs no database read (``_refuse_untrusted_agent_route``).
        - The channel is opt-in; off ⇒ refused. Whether it is on is resolved from the database
          on THIS request (``services/agent_access.py``: the switch on the Providers screen,
          else ``HANGAR_AGENT_ACCESS``), so switching it off refuses the next call without a
          restart — existing tokens are suspended, not deleted.
        - forward-auth: the peer must be the trusted proxy, exactly as for any UI request; an
          identity header, when the proxy sends one, must be the allowed operator.
        - oidc / disabled: no session or header is consulted on this prefix — the token is the
          credential, and it is bound to the mode and issuer it was created under.
        An operator session or identity header without a token is never enough here.

        The service token (``HANGAR_AGENT_SERVICE_TOKEN``) takes exactly this path too: the same
        proxy checks, the same channel switch, the same ``authenticate`` call (which tries it
        first, in constant time), the same rate limit (keyed ``service-token``) and the actor
        ``agent:service-token``. It is never consulted outside the agent paths.
        """
        from hangar.persistence.db import get_sessionmaker

        # The proxy checks read only the request, so they run first: a peer that is not the
        # trusted proxy is refused without costing a database read.
        refused = self._refuse_untrusted_agent_route(request)
        if refused is not None:
            return refused
        # A peer that has used its failed-authentication budget is answered 429 before any token
        # is looked at (and before a database read), so guessing a token is bounded per address.
        # Successful requests never count toward it.
        # Keyed on the CLIENT (X-Forwarded-For from a proxy in HANGAR_FORWARDED_ALLOW_IPS), not
        # the direct peer: keyed on the proxy, one bad client would lock out every agent user.
        client = client_address(request)
        wait = auth_failure_limiter.blocked(client)
        if wait is not None:
            log.warning("agent.auth_failures_throttled", path=request.url.path, client=client)
            return agent_error_response(
                429,
                AgentErrorCode.rate_limited,
                "Too many requests from this address failed authentication.",
                f"Wait {wait} seconds, then call Hangar again with a current agent token.",
                retry_after_seconds=wait,
            )
        # One short session for the rest of the admission decision; it is closed before the
        # request runs.
        async with get_sessionmaker()() as session:
            admitted = await self._admit_agent(request, session)
        if isinstance(admitted, Response):
            return admitted
        principal = admitted
        settings = self.settings
        mode = settings.access_mode
        # The service token is one principal for every caller behind it (a platform in front
        # of Hangar), so it has its own, larger budget (HANGAR_AGENT_PLATFORM_RATE_LIMIT).
        service = principal.token_id == SERVICE_TOKEN_ID
        wait = limiter.check(
            principal.token_id, limit=settings.agent_platform_rate_limit if service else None
        )
        if wait is not None:
            return agent_error_response(
                429,
                AgentErrorCode.rate_limited,
                "The service token exceeded its request budget (HANGAR_AGENT_PLATFORM_RATE_LIMIT)."
                if service
                else "This agent token exceeded its request budget.",
                f"Wait {wait} seconds before calling Hangar again.",
                retry_after_seconds=wait,
            )
        request.state.agent = principal
        request.state.actor = f"agent:{principal.token_id}"
        request.state.access_mode = mode.value if mode else None
        return await call_next(request)

    def _refuse_untrusted_agent_route(self, request: Request) -> Response | None:
        """forward-auth's proxy checks for an agent request (no database read); ``None`` = pass.

        The peer must be the trusted proxy, exactly as for any UI request; an identity header,
        when the proxy sends one, must be the allowed operator. Other modes have no such check.
        """
        settings = self.settings
        path = request.url.path
        if settings.access_mode is not AccessMode.forward_auth:
            return None
        if not _peer_trusted(request, settings):
            log.warning(
                "agent.untrusted_peer",
                path=path,
                peer=direct_peer(request),
                client=client_address(request),
            )
            return agent_error_response(
                403,
                AgentErrorCode.untrusted_peer,
                "This request did not come through Hangar's trusted proxy.",
                "Use the proxy URL the operator uses for Hangar, not Hangar's own address.",
            )
        identity = request.headers.get(settings.forward_auth_user_header)
        if identity and identity.strip() not in settings.forward_auth_allowed_users_list:
            log.warning("agent.identity_mismatch", path=path)
            return agent_error_response(
                403,
                AgentErrorCode.identity_mismatch,
                "The proxy identified a user who may not use Hangar.",
                "Use the operator's proxy route for the agent channel.",
            )
        return None

    async def _admit_agent(
        self, request: Request, session: AsyncSession
    ) -> AgentPrincipal | Response:
        """The database-backed admission checks (channel on, then the token); refusal or agent."""
        from hangar.services import agent_access

        settings = self.settings
        path = request.url.path
        state = await agent_access.resolve(session, settings)
        if not state.enabled:
            return agent_error_response(
                403,
                AgentErrorCode.agent_access_disabled,
                "The agent channel is disabled on this Hangar instance.",
                state.how_to_enable(),
            )

        token = bearer_token(request.headers.get("Authorization"))
        principal, reason = await authenticate(session, token, settings)
        if principal is None:
            client = client_address(request)
            auth_failure_limiter.record(client)
            log.warning("agent.token_rejected", path=path, reason=reason, client=client)
            return agent_error_response(
                401,
                AgentErrorCode.invalid_token,
                "The agent token is missing, invalid, expired or revoked.",
                invalid_token_action(settings),
            )
        return principal


def current_actor(request: Request) -> str:
    """FastAPI helper: the resolved actor for audit (always non-null past middleware)."""
    return getattr(request.state, "actor", None) or "unknown"
