"""Which addresses a wildcard bind (``0.0.0.0`` / ``::``) actually listens on.

Constitution III forbids binding a non-private/public *interface* without
``HANGAR_ALLOW_PUBLIC_BIND``. A wildcard bind listens on every interface the network
namespace has, so whether it is public depends on those interfaces, not on the literal
``0.0.0.0``. Inside a container on a bridge network (the Compose stack, Hola) they are
loopback plus a private bridge address, which is not a public bind; on a host, or a
container with ``--network host``, a public address may be among them, which is.

Linux only, read from ``/proc``. Wherever the interfaces cannot be read, the answer is
``None`` and the caller treats the bind as public: the gate fails closed.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

_FIB_TRIE = Path("/proc/net/fib_trie")
_IF_INET6 = Path("/proc/net/if_inet6")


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
