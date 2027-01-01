"""Platform mode: the agent paths answer only the platform's own network (spec 008 FR-004d).

With ``HANGAR_AGENT_AUTH=platform`` an authenticating platform in front of Hangar owns agent
access, so ``/mcp`` and ``/api/v1/agent/`` have exactly one legitimate caller. For anyone else
they should not exist, so a refused request is handled **exactly as a request for a path
Hangar does not have**: :func:`route_as_unknown_path` points it at a path no route serves, of
the same shape (``/api/v1/<unknown>`` for ``/api/v1/agent/*``, ``/<unknown>`` for ``/mcp``,
trailing slash kept), and the ordinary operator branch answers it — forward-auth's 403 from a
peer that is not the proxy, oidc's 401 without a session, the SPA's ``index.html`` (GET) or
405 (POST) when it is mounted, else the router's 404. Whatever an unknown path gets, a refused
agent request gets, byte for byte, so an outsider learns nothing: not that the path exists, not
whether the channel is on, not whether a bearer was right. It happens before anything on the
agent branch — the forward-auth agent checks, the failed-authentication throttle, the
agent-access switch (a database read) and any token comparison — so an outsider cannot spend
the platform's failure budget either. It is logged only as an unknown path would be (plus one
debug line naming the reason).

Refused, in this order:

1. **A direct peer outside ``HANGAR_AGENT_PLATFORM_PEERS``** (:func:`direct_peer` — the TCP
   connection, never ``X-Forwarded-For``, which any client can write). ``local`` there means
   the networks of the container's own non-loopback interfaces — which includes every other
   container on those networks, a reverse proxy among them. Rules 2 and 3 are what keep a
   relaying proxy out.
2. **Proxy-forwarding headers** (:data:`FORWARDING_HEADERS`). A reverse proxy that relays
   public traffic often shares a network with the platform, and it usually announces itself
   with one of them. Best effort: a proxy can be configured to add none. A platform that adds
   such headers itself can set ``HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED=true``; even then they
   are refused from a peer that is also in ``HANGAR_FORWARDED_ALLOW_IPS`` or
   ``HANGAR_TRUSTED_PROXY_CIDR``, because that is how Hangar has been told which machine is the
   reverse proxy.
3. **A Host header that is not one of the container's own addresses**
   (``HANGAR_AGENT_PLATFORM_HOST_CHECK=self``, the default). A platform that addresses the
   container directly sends ``Host: <container ip>:<port>``; a reverse proxy relaying a public
   request sends the public hostname, whatever headers it adds or strips. ``off`` skips it.

**This needs uvicorn's own proxy-header handling off** (``proxy_headers=False``, which the
launcher sets — ``hangar.__main__.server_options``, asserted by the startup-gate unit tests):
with it on, uvicorn rewrites the ASGI client from ``X-Forwarded-For`` before the app runs, and
the "direct peer" read here would be a client-written value. Anyone serving ``hangar.main:app``
with their own uvicorn command must pass ``--no-proxy-headers``.

In ``tokens`` mode nothing here applies.
"""

from __future__ import annotations

import ipaddress

import structlog
from starlette.requests import Request

from hangar import netif
from hangar.auth.agent_tokens import is_agent_path
from hangar.auth.client_address import address_in, direct_peer, forwarded_allow_ips_networks
from hangar.config import AgentAuthMode, Settings

log = structlog.get_logger(__name__)

# The headers a proxy relaying someone else's request commonly adds (lower-case, as Starlette
# stores them). Best effort: a proxy can be configured to send none of them, which is what the
# Host check (HANGAR_AGENT_PLATFORM_HOST_CHECK) is for.
FORWARDING_HEADERS = (
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-forwarded-port",
    "x-forwarded-prefix",
    "x-forwarded-server",
    "forwarded",
    "x-real-ip",
    "via",
    "cf-connecting-ip",
    "true-client-ip",
    "x-client-ip",
    "x-cluster-client-ip",
    "fastly-client-ip",
)

# The path segment a refused agent request is routed to. No route serves it (asserted by the
# platform-peer tests), so the request gets exactly what any unknown path of its shape gets.
UNROUTED_SEGMENT = "hangar-unrouted-agent-path"


def _relays_outside_traffic(request: Request, settings: Settings, peer: str | None) -> bool:
    """Whether the request carries proxy-forwarding headers that platform mode refuses."""
    if not any(h in request.headers for h in FORWARDING_HEADERS):
        return False
    if not settings.agent_platform_allow_forwarded:
        return True
    # Opted in, but this peer is the machine Hangar was told is the reverse proxy.
    proxies = forwarded_allow_ips_networks(settings.forwarded_allow_ips)
    return address_in(peer, proxies) or address_in(peer, settings.trusted_proxy_networks)


def _is_port(text: str) -> bool:
    return text.isascii() and text.isdigit()


def _host_address(request: Request) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The IP literal the one Host header names (``10.0.0.5``, ``10.0.0.5:8000``,
    ``[fd00::5]:8000``), or ``None`` — a hostname, a malformed value, none or several."""
    values = request.headers.getlist("host")
    if len(values) != 1:
        return None
    host = values[0].strip()
    if host.startswith("["):
        literal, bracket, rest = host[1:].partition("]")
        if not bracket or (rest and not (rest[0] == ":" and _is_port(rest[1:]))):
            return None
    elif host.count(":") <= 1:
        literal, sep, port = host.partition(":")
        if sep and not _is_port(port):
            return None
    else:
        return None  # an unbracketed IPv6 literal is not a Host value (RFC 9110 §7.2)
    try:
        ip = ipaddress.ip_address(literal)
    except ValueError:
        return None
    if host.startswith("[") != (ip.version == 6):
        return None  # brackets hold an IPv6 literal, and only brackets do
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _host_is_self(request: Request) -> bool:
    """Whether Host names one of the container's own addresses (read once per process)."""
    local = netif.local_interfaces()
    ip = _host_address(request)
    return local is not None and ip is not None and ip in local.addresses


def is_agent_path_alias(path: str) -> bool:
    """``/mcp/`` and the like: not an agent path, but the router would redirect it to one.

    Starlette's ``redirect_slashes`` answers a path that matches a route only with the slash
    toggled with a 307 to that route — which would tell an outsider the route exists.
    """
    toggled = path[:-1] if path.endswith("/") else path + "/"
    return not is_agent_path(path) and is_agent_path(toggled)


def refuse_outside_platform(request: Request, settings: Settings) -> bool:
    """Whether platform mode answers this agent-path request as if the path did not exist."""
    if settings.agent_auth is not AgentAuthMode.platform:
        return False
    path = request.url.path
    peer = direct_peer(request)
    if not address_in(peer, settings.agent_platform_peer_networks):
        # Debug only: an internet-facing install would otherwise log every scanner's address.
        log.debug("agent.platform_peer_refused", path=path, peer=peer)
        return True
    if _relays_outside_traffic(request, settings, peer):
        log.debug("agent.platform_forwarded_refused", path=path, peer=peer)
        return True
    if settings.agent_platform_host_check and not _host_is_self(request):
        log.debug("agent.platform_host_refused", path=path, peer=peer)
        return True
    return False


def unknown_path_like(path: str) -> str:
    """A path no route serves, of ``path``'s shape: under ``/api/v1/`` for the agent API, at
    the root for ``/mcp``, with ``path``'s trailing slash (or not)."""
    prefix = "/api/v1/" if path.startswith("/api/") else "/"
    return prefix + UNROUTED_SEGMENT + ("/" if path.endswith("/") else "")


def route_as_unknown_path(request: Request) -> None:
    """Point ``request`` at :func:`unknown_path_like` its path, for the router to answer."""
    target = unknown_path_like(request.url.path)
    request.scope["path"] = target
    request.scope["raw_path"] = target.encode()
