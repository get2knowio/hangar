"""Which address a request came from — the direct peer and the client behind a proxy.

Two different questions get two different answers here:

- **The direct peer** (:func:`direct_peer`): the address of the TCP connection Hangar accepted.
  Behind a reverse proxy that is the proxy. Trust decisions use only this —
  ``HANGAR_TRUSTED_PROXY_CIDR`` asks "is the machine talking to me the proxy?", and an
  ``X-Forwarded-For`` header is something any client can write.
- **The client** (:func:`client_address`): the address of whoever is behind the proxy, taken
  from ``X-Forwarded-For`` only when the direct peer is in ``HANGAR_FORWARDED_ALLOW_IPS`` (the
  semantics of uvicorn's ``forwarded_allow_ips``). The failed-authentication throttle and logs
  use this, so one client behind the proxy cannot spend every other client's budget.

uvicorn's own proxy-header handling rewrites the ASGI ``client`` in place before the
application sees it, which would leave nothing for the trust check to read but the forwarded
value. So the launcher turns it off (``hangar.__main__.server_options``) and
:class:`ClientAddressMiddleware` — the outermost layer of the app — records the direct peer
first and then applies uvicorn's ``ProxyHeadersMiddleware`` itself.
"""

from __future__ import annotations

import ipaddress
from typing import Any, cast

from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

# The ASGI scope key holding the direct peer's host, recorded before any proxy-header rewrite.
DIRECT_PEER_KEY = "hangar.direct_peer"


def forwarded_allow_ips_problem(value: str) -> str | None:
    """Why ``HANGAR_FORWARDED_ALLOW_IPS`` is malformed (G26), or ``None`` when it is usable.

    Accepted: ``*``, or a comma-separated list of IP addresses and networks (CIDR, host bits
    clear). uvicorn would quietly treat anything else as a literal that never matches, so a
    typo would silently turn the setting off; Hangar refuses it instead.
    """
    raw = value.strip()
    if raw == "*":
        return None
    if not raw:
        return (
            "HANGAR_FORWARDED_ALLOW_IPS is empty. Set it to the reverse proxy's address or "
            "network (e.g. 172.30.5.0/24), or leave it unset for the default 127.0.0.1."
        )
    bad: list[str] = []
    for part in raw.split(","):
        item = part.strip()
        if item == "*":
            bad.append("* (only valid on its own)")
            continue
        try:
            if "/" in item:
                ipaddress.ip_network(item, strict=True)
            else:
                ipaddress.ip_address(item)
        except ValueError:
            bad.append(repr(item))
    if bad:
        return (
            "HANGAR_FORWARDED_ALLOW_IPS must be '*' or a comma-separated list of IP addresses "
            "and networks (CIDR with the host bits clear, e.g. 172.30.5.0/24); not usable: "
            + ", ".join(bad)
            + "."
        )
    return None


class ClientAddressMiddleware:
    """Record the direct peer, then honour ``X-Forwarded-*`` from the allowed proxies only."""

    def __init__(self, app: Any, forwarded_allow_ips: str) -> None:
        self._inner = ProxyHeadersMiddleware(app, trusted_hosts=forwarded_allow_ips.strip())

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            scope[DIRECT_PEER_KEY] = client[0] if client else None
        await self._inner(cast(Any, scope), receive, send)


def direct_peer(request: Any) -> str | None:
    """The address of the connection itself (the proxy, behind one) — for trust decisions."""
    scope = getattr(request, "scope", None)
    if isinstance(scope, dict) and DIRECT_PEER_KEY in scope:
        return cast("str | None", scope[DIRECT_PEER_KEY])
    # Not wrapped by ClientAddressMiddleware (a bare test request): nothing has rewritten the
    # client, so it is still the direct peer.
    client = getattr(request, "client", None)
    return client.host if client else None


def client_address(request: Any) -> str:
    """The client's address (from an allowed proxy's ``X-Forwarded-For``) — throttling, logs."""
    client = getattr(request, "client", None)
    return client.host if client and client.host else "unknown"
