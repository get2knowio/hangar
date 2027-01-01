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


def _address_list_problems(raw: str, star: str = "* (only valid on its own)") -> list[str]:
    """The entries of a comma-separated IP/CIDR list that are not usable (``*`` included)."""
    bad: list[str] = []
    for part in raw.split(","):
        item = part.strip()
        if item == "*":
            bad.append(star)
            continue
        try:
            if "/" in item:
                ipaddress.ip_network(item, strict=True)
            else:
                ipaddress.ip_address(item)
        except ValueError:
            bad.append(repr(item))
    return bad


_IPV4_MAPPED = ipaddress.IPv6Network("::ffff:0:0/96")


def _as_ipv4_if_mapped(
    net: ipaddress.IPv4Network | ipaddress.IPv6Network,
) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    """An IPv4-mapped IPv6 network (``::ffff:10.0.0.0/104``) as the IPv4 network it maps."""
    if isinstance(net, ipaddress.IPv6Network) and net.subnet_of(_IPV4_MAPPED):
        return ipaddress.IPv4Network(
            (int(net.network_address) & 0xFFFFFFFF, net.prefixlen - 96), strict=False
        )
    return net


def parse_address_list(value: str) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """The networks a comma-separated IP/CIDR list names (an address is a one-host network).

    Unusable entries are skipped — the startup gate refuses a list holding any (G26, G28) —
    so a list that slipped past the gate can only ever match FEWER peers, never more. An
    IPv4-mapped IPv6 entry (``::ffff:10.0.0.5``) is read as the IPv4 address it maps, which
    is what a dual-stack socket reports such a peer as (:func:`address_in`).
    """
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for part in value.split(","):
        item = part.strip()
        try:
            nets.append(_as_ipv4_if_mapped(ipaddress.ip_network(item, strict="/" in item)))
        except ValueError:
            continue
    return nets


def covers_every_address(nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    """Whether ``nets`` together cover all of IPv4 or all of IPv6 (collapsed per version).

    ``0.0.0.0/1,128.0.0.0/1`` is everyone as surely as ``0.0.0.0/0``; so is an IPv6 network
    holding all of ``::ffff:0:0/96`` for IPv4, since :func:`address_in` compares an
    IPv4-mapped peer as its IPv4 address too.
    """
    v4 = [_as_ipv4_if_mapped(n) for n in nets]
    ipv4 = [n for n in v4 if isinstance(n, ipaddress.IPv4Network)]
    ipv6 = [n for n in v4 if isinstance(n, ipaddress.IPv6Network)]
    if any(n.prefixlen == 0 for n in ipaddress.collapse_addresses(ipv4)):
        return True
    if any(n.prefixlen == 0 for n in ipaddress.collapse_addresses(ipv6)):
        return True
    return any(_IPV4_MAPPED.subnet_of(n) for n in ipv6)


def address_in(
    address: str | None, nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network]
) -> bool:
    """Whether ``address`` (a peer host as ASGI reports it) is inside one of ``nets``.

    Not an IP address (a Unix socket, a test client's name) ⇒ ``False``. An IPv4-mapped IPv6
    peer (``::ffff:10.0.0.5``, a dual-stack socket) is also compared as its IPv4 address.
    """
    if not address:
        return False
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        candidates.append(ip.ipv4_mapped)
    return any(c in net for c in candidates for net in nets if c.version == net.version)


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
    bad = _address_list_problems(raw)
    if bad:
        return (
            "HANGAR_FORWARDED_ALLOW_IPS must be '*' or a comma-separated list of IP addresses "
            "and networks (CIDR with the host bits clear, e.g. 172.30.5.0/24); not usable: "
            + ", ".join(bad)
            + "."
        )
    return None


def forwarded_allow_ips_networks(
    value: str,
) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """The peers ``HANGAR_FORWARDED_ALLOW_IPS`` names; ``*`` is every address."""
    if value.strip() == "*":
        return [ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("::/0")]
    return parse_address_list(value)


# The HANGAR_AGENT_PLATFORM_PEERS entry that names the container's own attached networks.
LOCAL_PEERS = "local"


def split_local(value: str) -> tuple[bool, list[str]]:
    """``(names 'local', the other entries)`` for ``HANGAR_AGENT_PLATFORM_PEERS``."""
    parts = [p.strip() for p in value.split(",")]
    return (
        any(p.lower() == LOCAL_PEERS for p in parts),
        [p for p in parts if p.lower() != LOCAL_PEERS],
    )


def platform_peers_problem(
    value: str,
    local_networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] | None = None,
) -> str | None:
    """Why ``HANGAR_AGENT_PLATFORM_PEERS`` is malformed (G28), or ``None`` when it is usable.

    The same list syntax as ``HANGAR_FORWARDED_ALLOW_IPS`` (G26), stricter: no ``*`` and
    nothing that covers every address (:func:`covers_every_address`) — the point of the
    setting is to name the platform's own network, so "everyone" is never a usable answer.
    One extra entry is accepted: ``local``, the networks of the container's own non-loopback
    interfaces. ``local_networks`` is what it resolved to (``None``: the interfaces could
    not be read).
    """
    raw = value.strip()
    if not raw:
        return (
            "HANGAR_AGENT_PLATFORM_PEERS is empty. Set it to the platform's own address or "
            "network (e.g. 10.20.0.0/24), or to 'local'."
        )
    has_local, others = split_local(raw)
    rest = ",".join(others)
    bad = _address_list_problems(rest, star="*") if others else []
    if bad:
        return (
            "HANGAR_AGENT_PLATFORM_PEERS must be a comma-separated list of IP addresses and "
            "networks (CIDR with the host bits clear, e.g. 10.20.0.0/24; '*' is not accepted) "
            "and/or 'local'; not usable: " + ", ".join(bad) + "."
        )
    nets = parse_address_list(rest) if others else []
    if has_local:
        if local_networks is None:
            return (
                "HANGAR_AGENT_PLATFORM_PEERS names 'local', but this container's network "
                "interfaces could not be read (rtnetlink and /proc/net; Linux only). Name the "
                "platform's network explicitly instead (e.g. 10.20.0.0/24)."
            )
        if not local_networks:
            return (
                "HANGAR_AGENT_PLATFORM_PEERS names 'local', but this container has no "
                "non-loopback network interface, so 'local' names nothing. Name the "
                "platform's network explicitly instead (e.g. 10.20.0.0/24)."
            )
        nets = nets + list(local_networks)
    if covers_every_address(nets):
        return (
            "HANGAR_AGENT_PLATFORM_PEERS covers every address (e.g. 0.0.0.0/0, ::/0, "
            "0.0.0.0/1 with 128.0.0.0/1, or ::ffff:0:0/96 for all of IPv4). Name only the "
            "platform's own address or network."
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
