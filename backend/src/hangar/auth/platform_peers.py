"""Platform mode: the agent paths answer only the platform's own network (spec 008 FR-004d).

With ``HANGAR_AGENT_AUTH=platform`` an authenticating platform in front of Hangar owns agent
access, so ``/mcp`` and ``/api/v1/agent/`` have exactly one legitimate caller. For anyone else
they should not exist: a request whose **direct peer** (:func:`direct_peer` — the TCP
connection, never ``X-Forwarded-For``, which any client can write) is not in
``HANGAR_AGENT_PLATFORM_PEERS`` gets the router's own plain ``404 Not Found``, the answer to a
path Hangar does not have. That happens before anything else on the agent branch — the
forward-auth proxy checks, the failed-authentication throttle, the agent-access switch (a
database read) and any token comparison — so an outsider learns nothing (not that the path
exists, not whether the channel is on, not whether a bearer was right) and cannot spend the
platform's failure budget.

**Proxy-forwarding headers are refused too.** A reverse proxy that relays public traffic often
shares a network with the platform, and an operator who lists that network in
``HANGAR_AGENT_PLATFORM_PEERS`` would otherwise let the proxy carry any outside client to the
agent paths. A relay announces itself with ``X-Forwarded-For`` / ``X-Forwarded-Host`` /
``Forwarded`` / ``X-Real-IP``, so a request carrying any of them gets the same 404 — the
platform talks to Hangar directly. A platform that adds such headers itself can set
``HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED=true``; even then they are refused from a peer that is
also in ``HANGAR_FORWARDED_ALLOW_IPS`` or ``HANGAR_TRUSTED_PROXY_CIDR``, because that is how
Hangar has been told which machine is the reverse proxy.

In ``tokens`` mode nothing here applies.
"""

from __future__ import annotations

import structlog
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from hangar.auth.client_address import address_in, direct_peer, forwarded_allow_ips_networks
from hangar.config import AgentAuthMode, Settings

log = structlog.get_logger(__name__)

# The headers a proxy relaying someone else's request adds (lower-case, as Starlette stores).
FORWARDING_HEADERS = ("x-forwarded-for", "x-forwarded-host", "forwarded", "x-real-ip")


def _relays_outside_traffic(request: Request, settings: Settings, peer: str | None) -> bool:
    """Whether the request carries proxy-forwarding headers that platform mode refuses."""
    if not any(h in request.headers for h in FORWARDING_HEADERS):
        return False
    if not settings.agent_platform_allow_forwarded:
        return True
    # Opted in, but this peer is the machine Hangar was told is the reverse proxy.
    proxies = forwarded_allow_ips_networks(settings.forwarded_allow_ips)
    return address_in(peer, proxies) or address_in(peer, settings.trusted_proxy_networks)


def refuse_outside_platform(request: Request, settings: Settings) -> bool:
    """Whether platform mode answers this agent-path request as if the path did not exist."""
    if settings.agent_auth is not AgentAuthMode.platform:
        return False
    peer = direct_peer(request)
    if not address_in(peer, settings.agent_platform_peer_networks):
        # Debug only: an internet-facing install would otherwise log every scanner's address.
        log.debug("agent.platform_peer_refused", path=request.url.path, peer=peer)
        return True
    if _relays_outside_traffic(request, settings, peer):
        log.debug("agent.platform_forwarded_refused", path=request.url.path, peer=peer)
        return True
    return False


def not_found() -> Response:
    """The router's own answer to a path it does not have (FastAPI's 404 handler)."""
    return JSONResponse({"detail": "Not Found"}, status_code=404)
