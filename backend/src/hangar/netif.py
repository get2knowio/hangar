"""Which addresses a wildcard bind (``0.0.0.0`` / ``::``) actually listens on.

Constitution III forbids binding a non-private/public *interface* without
``HANGAR_ALLOW_PUBLIC_BIND``. A wildcard bind listens on every interface the network
namespace has, so whether it is public depends on those interfaces, not on the literal
``0.0.0.0``. Inside a container on a bridge network (the Compose stack, Hola) they are
loopback plus a private bridge address, which is not a public bind; on a host, or a
container with ``--network host``, a public address may be among them, which is.

Also: this namespace's own addresses, attached networks and gateways
(:func:`local_interfaces`), for platform mode's ``HANGAR_AGENT_PLATFORM_PEERS=local`` and Host
check (spec 008 FR-004d).

Linux only, read from ``/proc`` (and, for IPv4 addresses with their prefixes, rtnetlink). Wherever the interfaces cannot be read, the answer is
``None`` and the caller treats the bind as public: the gate fails closed.
"""

from __future__ import annotations

import functools
import ipaddress
import socket
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

_FIB_TRIE = Path("/proc/net/fib_trie")
_IF_INET6 = Path("/proc/net/if_inet6")
_ROUTE = Path("/proc/net/route")
_IPV6_ROUTE = Path("/proc/net/ipv6_route")


def _ipv4_local_addresses(fib_trie: str) -> set[ipaddress.IPv4Address]:
    """Addresses the kernel's ``fib_trie`` marks as ``host LOCAL`` (assigned to this host)."""
    found: set[ipaddress.IPv4Address] = set()
    last: str | None = None
    for line in fib_trie.splitlines():
        stripped = line.strip()
        if stripped.startswith("|--"):
            last = stripped[3:].strip()
        elif last and stripped.startswith("/32 host LOCAL"):
            try:
                found.add(ipaddress.IPv4Address(last))
            except ValueError:
                pass
    return found


def _ipv6_addresses(if_inet6: str) -> set[ipaddress.IPv6Address]:
    """Addresses listed in ``/proc/net/if_inet6`` (32 hex digits per line, first field)."""
    found: set[ipaddress.IPv6Address] = set()
    for line in if_inet6.splitlines():
        fields = line.split()
        if fields and len(fields[0]) == 32:
            try:
                found.add(ipaddress.IPv6Address(int(fields[0], 16)))
            except ValueError:
                pass
    return found


def _ipv6_interface_networks(if_inet6: str) -> set[tuple[ipaddress.IPv6Address, IPNetwork]]:
    """``(address, network)`` per ``/proc/net/if_inet6`` line (prefix length is field 3, hex)."""
    found: set[tuple[ipaddress.IPv6Address, IPNetwork]] = set()
    for line in if_inet6.splitlines():
        fields = line.split()
        if len(fields) < 3 or len(fields[0]) != 32:
            continue
        try:
            address = ipaddress.IPv6Address(int(fields[0], 16))
            network = ipaddress.IPv6Network(f"{address}/{int(fields[2], 16)}", strict=False)
        except ValueError:
            continue
        found.add((address, network))
    return found


def _ipv4_gateways(route: str) -> set[ipaddress.IPv4Address]:
    """Next hops named in ``/proc/net/route`` (``Gateway``, field 3: the kernel's in-memory
    ``__be32`` printed as a host-order hex word). Raises ``ValueError`` on a malformed line."""
    found: set[ipaddress.IPv4Address] = set()
    for line in route.splitlines()[1:]:  # the first line is the column header
        fields = line.split()
        if not fields:
            continue
        if len(fields) < 8 or len(fields[2]) != 8:
            raise ValueError(f"unexpected /proc/net/route line: {line!r}")
        raw = int(fields[2], 16).to_bytes(4, sys.byteorder)
        if raw != bytes(4):
            found.add(ipaddress.IPv4Address(raw))
    return found


def _ipv6_gateways(ipv6_route: str) -> set[ipaddress.IPv6Address]:
    """Next hops named in ``/proc/net/ipv6_route`` (field 5, 32 hex digits, network order).
    Raises ``ValueError`` on a malformed line."""
    found: set[ipaddress.IPv6Address] = set()
    for line in ipv6_route.splitlines():
        fields = line.split()
        if not fields:
            continue
        if len(fields) < 10 or len(fields[4]) != 32:
            raise ValueError(f"unexpected /proc/net/ipv6_route line: {line!r}")
        nexthop = ipaddress.IPv6Address(int(fields[4], 16))
        if not nexthop.is_unspecified:
            found.add(nexthop)
    return found


# rtnetlink (linux/netlink.h, linux/rtnetlink.h, linux/if_addr.h): enough to dump addresses.
_NLMSG_HDR = struct.Struct("=IHHII")  # length, type, flags, sequence, port id
_IFADDRMSG = struct.Struct("=BBBBI")  # family, prefix length, flags, scope, interface index
_RTATTR = struct.Struct("=HH")  # length, type
_NLMSG_ERROR, _NLMSG_DONE = 2, 3
_RTM_NEWADDR, _RTM_GETADDR = 20, 22
_NLM_F_REQUEST, _NLM_F_DUMP = 0x1, 0x300
_IFA_ADDRESS, _IFA_LOCAL = 1, 2


def _align4(n: int) -> int:
    return (n + 3) & ~3


def _rtattrs(data: bytes) -> dict[int, bytes]:
    """The attributes of one message body; ``ValueError`` when they do not tile it."""
    attrs: dict[int, bytes] = {}
    offset = 0
    while offset < len(data):
        if len(data) - offset < _RTATTR.size:
            raise ValueError("truncated rtattr")
        length, kind = _RTATTR.unpack_from(data, offset)
        if length < _RTATTR.size or offset + length > len(data):
            raise ValueError("rtattr length out of range")
        attrs[kind] = data[offset + _RTATTR.size : offset + length]
        offset += _align4(length)
    return attrs


def parse_ipv4_address_dump(
    data: bytes, sequence: int
) -> tuple[list[tuple[int, ipaddress.IPv4Interface]], bool]:
    """``([(interface index, own address/prefix)], done)`` from rtnetlink ``RTM_NEWADDR`` replies.

    Each address comes with the prefix length the kernel holds *for that address* — the
    network it is actually attached to — which no route can widen. The address is
    ``IFA_LOCAL`` (on a point-to-point link ``IFA_ADDRESS`` is the far end), else
    ``IFA_ADDRESS``. Anything malformed, an ``NLMSG_ERROR`` or a reply to another request
    raises ``ValueError``: the caller fails closed.
    """
    found: list[tuple[int, ipaddress.IPv4Interface]] = []
    offset = 0
    while offset < len(data):
        if len(data) - offset < _NLMSG_HDR.size:
            raise ValueError("truncated netlink header")
        length, kind, _flags, seq, _port = _NLMSG_HDR.unpack_from(data, offset)
        if length < _NLMSG_HDR.size or offset + length > len(data):
            raise ValueError("netlink message length out of range")
        if seq != sequence:
            raise ValueError("netlink reply to another request")
        body = data[offset + _NLMSG_HDR.size : offset + length]
        offset += _align4(length)
        if kind == _NLMSG_DONE:
            return found, True
        if kind == _NLMSG_ERROR:
            raise ValueError("netlink returned an error")
        if kind != _RTM_NEWADDR:
            raise ValueError(f"unexpected netlink message type {kind}")
        if len(body) < _IFADDRMSG.size:
            raise ValueError("truncated ifaddrmsg")
        family, prefixlen, _f, _scope, index = _IFADDRMSG.unpack_from(body)
        if family != socket.AF_INET:
            continue
        attrs = _rtattrs(body[_IFADDRMSG.size :])
        raw = attrs.get(_IFA_LOCAL, attrs.get(_IFA_ADDRESS))
        if raw is None or len(raw) != 4 or prefixlen > 32:
            raise ValueError("RTM_NEWADDR without a usable IPv4 address")
        found.append((index, ipaddress.IPv4Interface((raw, prefixlen))))
    return found, False


def _netlink_ipv4_addresses() -> list[tuple[int, ipaddress.IPv4Interface]]:
    """Dump this namespace's IPv4 addresses over rtnetlink (``OSError``/``ValueError`` on failure)."""
    sequence = 1
    request = _NLMSG_HDR.pack(
        _NLMSG_HDR.size + _IFADDRMSG.size,
        _RTM_GETADDR,
        _NLM_F_REQUEST | _NLM_F_DUMP,
        sequence,
        0,
    ) + _IFADDRMSG.pack(socket.AF_INET, 0, 0, 0, 0)
    found: list[tuple[int, ipaddress.IPv4Interface]] = []
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE) as sock:
        sock.settimeout(5)
        sock.sendto(request, (0, 0))
        while True:
            chunk = sock.recv(1 << 16)
            if not chunk:
                raise ValueError("netlink closed before the dump finished")
            part, done = parse_ipv4_address_dump(chunk, sequence)
            found.extend(part)
            if done:
                return found


@dataclass(frozen=True)
class LocalInterfaces:
    """This network namespace's own non-loopback addresses, the networks they sit on, and
    the gateways on those networks.

    ``networks`` come from each address's own prefix (IPv4 over rtnetlink, IPv6 from
    ``/proc/net/if_inet6``), never from routes: a device route (a VPN's ``AllowedIPs``, a CNI
    plugin's, ``10.0.0.0/8 dev eth1``) names where packets go, not a network the container was
    attached to. Loopback is left out, and so is IPv6 link-local (``fe80::/10``): the kernel
    gives every interface one automatically, so it names no network anyone attached the
    container to.

    ``gateways`` are the next hops of this namespace's routes. On a Docker bridge network the
    gateway is the host itself: a published port's forwarder (``docker-proxy``) connects from
    it, so everything that reaches the port — any local process on the host — arrives from
    that address. It is inside ``networks`` but is not a peer :meth:`admits`.
    """

    addresses: frozenset[IPAddress]
    networks: tuple[IPNetwork, ...]
    gateways: frozenset[IPAddress] = frozenset()

    def admits(self, ip: IPAddress) -> bool:
        """Whether ``ip`` is on one of :attr:`networks` and is not one of :attr:`gateways`."""
        return ip not in self.gateways and any(
            ip.version == n.version and ip in n for n in self.networks
        )


def read_local_interfaces(
    ipv4: list[tuple[int, ipaddress.IPv4Interface]],
    if_inet6: str | None,
    route: str = "",
    ipv6_route: str | None = None,
) -> LocalInterfaces:
    """:class:`LocalInterfaces` from the IPv4 address dump and the text of ``if_inet6``,
    ``/proc/net/route`` and ``/proc/net/ipv6_route`` (unit-tested). A malformed route table
    raises ``ValueError``."""
    addresses: set[IPAddress] = set()
    networks: set[IPNetwork] = set()
    for _index, interface in ipv4:
        if interface.ip.is_loopback:
            continue
        addresses.add(interface.ip)
        networks.add(interface.network)
    for address, network in _ipv6_interface_networks(if_inet6 or ""):
        if address.is_loopback or address.is_link_local:
            continue
        addresses.add(address)
        networks.add(network)
    gateways: set[IPAddress] = set(_ipv4_gateways(route))
    gateways |= _ipv6_gateways(ipv6_route or "")
    ordered = sorted(networks, key=lambda n: (n.version, n.network_address, n.prefixlen))
    return LocalInterfaces(
        addresses=frozenset(addresses), networks=tuple(ordered), gateways=frozenset(gateways)
    )


@functools.cache
def _local_interfaces_at_startup() -> LocalInterfaces | None:
    try:
        ipv4 = _netlink_ipv4_addresses()
        route = _ROUTE.read_text()
    except (OSError, ValueError):
        return None
    try:
        if_inet6: str | None = _IF_INET6.read_text()
    except FileNotFoundError:
        if_inet6 = None  # the kernel has no IPv6
    except OSError:
        return None
    ipv6_route: str | None = None
    if if_inet6 is not None:
        try:
            ipv6_route = _IPV6_ROUTE.read_text()
        except OSError:
            return None  # IPv6 addresses but no readable routes: its gateways are unknown
    try:
        return read_local_interfaces(ipv4, if_inet6, route, ipv6_route)
    except ValueError:
        return None


def local_interfaces() -> LocalInterfaces | None:
    """This container's own interfaces, read once per process; ``None`` when unreadable.

    Read once: the platform-peer and Host checks (``auth/platform_peers.py``) consult it on
    every agent request, and the startup gate (G28) refuses a configuration that needs it
    when it is ``None`` or empty. Linux only (rtnetlink and ``/proc``); anywhere else, and
    whenever any part cannot be read or parsed, it is ``None``.
    """
    return _local_interfaces_at_startup()


def wildcard_bind_addresses(host_ip: IPAddress) -> set[IPAddress] | None:
    """The addresses a bind to the unspecified ``host_ip`` would listen on, or ``None``.

    ``0.0.0.0`` covers every IPv4 address; ``::`` covers every IPv6 address and, on a
    dual-stack socket, every IPv4 address too. ``None`` means they could not be read.
    """
    try:
        ipv4: set[IPAddress] = set(_ipv4_local_addresses(_FIB_TRIE.read_text()))
    except OSError:
        return None
    if host_ip.version == 4:
        return ipv4
    try:
        ipv6: set[IPAddress] = set(_ipv6_addresses(_IF_INET6.read_text()))
    except FileNotFoundError:
        ipv6 = set()  # the kernel has no IPv6: nothing more to listen on
    except OSError:
        return None
    return ipv4 | ipv6


def is_internal(ip: IPAddress) -> bool:
    """Loopback, private or link-local: reachable only from a network the operator controls."""
    return ip.is_loopback or ip.is_private or ip.is_link_local
