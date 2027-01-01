"""Which addresses a wildcard bind (``0.0.0.0`` / ``::``) actually listens on.

Constitution III forbids binding a non-private/public *interface* without
``HANGAR_ALLOW_PUBLIC_BIND``. A wildcard bind listens on every interface the network
namespace has, so whether it is public depends on those interfaces, not on the literal
``0.0.0.0``. Inside a container on a bridge network (the Compose stack, Hola) they are
loopback plus a private bridge address, which is not a public bind; on a host, or a
container with ``--network host``, a public address may be among them, which is.

Also: this namespace's own addresses and attached networks (:func:`local_interfaces`), for
platform mode's ``HANGAR_AGENT_PLATFORM_PEERS=local`` and Host check (spec 008 FR-004d).

Linux only, read from ``/proc``. Wherever the interfaces cannot be read, the answer is
``None`` and the caller treats the bind as public: the gate fails closed.
"""

from __future__ import annotations

import functools
import ipaddress
from dataclasses import dataclass
from pathlib import Path

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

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


def _ipv4_link_networks(fib_trie: str) -> set[ipaddress.IPv4Network]:
    """The directly attached networks ``fib_trie`` lists (``/N link UNICAST`` under a leaf)."""
    found: set[ipaddress.IPv4Network] = set()
    last: str | None = None
    for line in fib_trie.splitlines():
        stripped = line.strip()
        if stripped.startswith("|--"):
            last = stripped[3:].strip()
            continue
        fields = stripped.split()
        if last and len(fields) == 3 and fields[1:] == ["link", "UNICAST"]:
            try:
                found.add(ipaddress.IPv4Network(f"{last}{fields[0]}", strict=False))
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


@dataclass(frozen=True)
class LocalInterfaces:
    """This network namespace's own non-loopback addresses and the networks they sit on.

    Loopback is left out, and so is IPv6 link-local (``fe80::/10``): the kernel gives every
    interface one automatically, so it names no network anyone attached the container to.
    """

    addresses: frozenset[IPAddress]
    networks: tuple[IPNetwork, ...]


def read_local_interfaces(fib_trie: str, if_inet6: str | None) -> LocalInterfaces:
    """:class:`LocalInterfaces` from the text of ``fib_trie`` and ``if_inet6`` (unit-tested)."""
    v4_addresses = {a for a in _ipv4_local_addresses(fib_trie) if not a.is_loopback}
    # A directly attached network counts only when one of our own addresses is inside it.
    v4_networks = {n for n in _ipv4_link_networks(fib_trie) if any(a in n for a in v4_addresses)}
    addresses: set[IPAddress] = set(v4_addresses)
    networks: set[IPNetwork] = set(v4_networks)
    for address, network in _ipv6_interface_networks(if_inet6 or ""):
        if address.is_loopback or address.is_link_local:
            continue
        addresses.add(address)
        networks.add(network)
    ordered = sorted(networks, key=lambda n: (n.version, n.network_address, n.prefixlen))
    return LocalInterfaces(addresses=frozenset(addresses), networks=tuple(ordered))


@functools.cache
def _local_interfaces_at_startup() -> LocalInterfaces | None:
    try:
        fib_trie = _FIB_TRIE.read_text()
    except OSError:
        return None
    try:
        if_inet6: str | None = _IF_INET6.read_text()
    except FileNotFoundError:
        if_inet6 = None  # the kernel has no IPv6
    except OSError:
        return None
    return read_local_interfaces(fib_trie, if_inet6)


def local_interfaces() -> LocalInterfaces | None:
    """This container's own interfaces, read once per process; ``None`` when unreadable.

    Read once: the platform-peer and Host checks (``auth/platform_peers.py``) consult it on
    every agent request, and the startup gate (G28) refuses a configuration that needs it
    when it is ``None`` or empty. Linux only (``/proc``); anywhere else it is ``None``.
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
