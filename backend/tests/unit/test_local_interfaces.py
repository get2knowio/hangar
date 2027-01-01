"""The container's own interfaces, for platform mode's ``local`` peers and Host check (spec 008).

Read from rtnetlink and ``/proc`` (Linux, no dependency beyond the standard library): the
non-loopback addresses assigned to this network namespace, the networks they are configured
on (each address's own prefix — never a route) and the gateways the namespace routes through
(excluded from ``local``). Loopback and IPv6 link-local are left out. Unreadable or unparsable ⇒ ``None``, which the startup gate (G28) refuses when the
configuration needs it.
"""

from __future__ import annotations

import ipaddress
import struct
import sys
from pathlib import Path

import pytest

import hangar.netif as netif


# rtnetlink RTM_NEWADDR replies, built the way the kernel lays them out.
def _nlmsg(kind: int, body: bytes, seq: int = 1) -> bytes:
    length = 16 + len(body)
    pad = b"\0" * ((4 - length % 4) % 4)
    return struct.pack("=IHHII", length, kind, 2, seq, 4242) + body + pad


def _rtattr(kind: int, value: bytes) -> bytes:
    length = 4 + len(value)
    return struct.pack("=HH", length, kind) + value + b"\0" * ((4 - length % 4) % 4)


def _newaddr(
    address: str, prefixlen: int, index: int, *, peer: str | None = None, family: int = 2
) -> bytes:
    body = struct.pack("=BBBBI", family, prefixlen, 0, 0, index)
    packed = ipaddress.ip_address(address).packed
    body += _rtattr(1, ipaddress.ip_address(peer).packed if peer else packed)  # IFA_ADDRESS
    body += _rtattr(2, packed)  # IFA_LOCAL
    body += _rtattr(3, b"eth0\0")  # IFA_LABEL, ignored
    return _nlmsg(20, body)


DONE = _nlmsg(3, struct.pack("=i", 0))


def _v4(*pairs: tuple[int, str]) -> list[tuple[int, ipaddress.IPv4Interface]]:
    return [(index, ipaddress.IPv4Interface(text)) for index, text in pairs]


# Two attached Docker networks (eth0, eth1), loopback, and a point-to-point address.
IPV4 = _v4((1, "127.0.0.1/8"), (2, "172.18.0.5/16"), (3, "172.30.5.9/24"))

ROUTE = (
    "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
    "eth0\t00000000\t010012AC\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
    "eth0\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
    "eth1\t00051EAC\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n"
    # A device route wider than any address's own prefix: it must not widen anything.
    "eth1\t0000000A\t00000000\t0001\t0\t0\t0\t000000FF\t0\t0\t0\n"
)

IF_INET6 = (
    "00000000000000000000000000000001 01 80 10 80       lo\n"
    "fe80000000000000004200fffeac1205 02 40 20 80     eth0\n"
    "fd000007000000000000000000000002 02 40 00 80     eth0\n"
)

IPV6_ROUTE = (
    "fd000007000000000000000000000000 40 00000000000000000000000000000000 00 "
    "00000000000000000000000000000000 00000100 00000001 00000000 00000001     eth0\n"
    "00000000000000000000000000000000 00 00000000000000000000000000000000 00 "
    "fd000007000000000000000000000001 00000400 00000001 00000000 00000003     eth0\n"
)


def _ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    return ipaddress.ip_address(text)


def test_own_addresses_attached_networks_and_gateways() -> None:
    got = netif.read_local_interfaces(IPV4, IF_INET6, ROUTE, IPV6_ROUTE)
    assert got.addresses == {_ip("172.18.0.5"), _ip("172.30.5.9"), _ip("fd00:7::2")}
    assert [str(n) for n in got.networks] == ["172.18.0.0/16", "172.30.5.0/24", "fd00:7::/64"]
    assert got.gateways == {_ip("172.18.0.1"), _ip("fd00:7::1")}


def test_a_device_route_does_not_widen_the_networks() -> None:
    # 10.0.0.0/8 dev eth1 is in ROUTE, but no address of ours is configured inside it.
    got = netif.read_local_interfaces(IPV4, None, ROUTE)
    assert not got.admits(_ip("10.1.2.3"))
    assert [str(n) for n in got.networks] == ["172.18.0.0/16", "172.30.5.0/24"]


def test_admits_the_networks_but_not_their_gateways() -> None:
    got = netif.read_local_interfaces(IPV4, IF_INET6, ROUTE, IPV6_ROUTE)
    for peer in ("172.18.0.7", "172.18.255.254", "172.30.5.1", "fd00:7::99"):
        assert got.admits(_ip(peer)), peer
    for peer in ("172.18.0.1", "fd00:7::1", "172.19.0.7", "127.0.0.1", "fd00:8::1"):
        assert not got.admits(_ip(peer)), peer


def test_without_ipv6_only_ipv4_is_read() -> None:
    got = netif.read_local_interfaces(IPV4, None, ROUTE)
    assert [str(n) for n in got.networks] == ["172.18.0.0/16", "172.30.5.0/24"]
    assert got.gateways == {_ip("172.18.0.1")}


def test_loopback_only_is_empty() -> None:
    got = netif.read_local_interfaces(IPV4[:1], IF_INET6.splitlines()[0], ROUTE.splitlines()[0])
    assert got.addresses == frozenset() and got.networks == () and got.gateways == frozenset()


@pytest.mark.parametrize(
    "route",
    [ROUTE + "eth0\t0000\n", ROUTE + "eth0\t00000000\tZZZZZZZZ\t0003\t0\t0\t0\t0\n"],
)
def test_a_malformed_ipv4_route_table_raises(route: str) -> None:
    with pytest.raises(ValueError):
        netif.read_local_interfaces(IPV4, None, route)


def test_a_malformed_ipv6_route_table_raises() -> None:
    with pytest.raises(ValueError):
        netif.read_local_interfaces(IPV4, IF_INET6, ROUTE, IPV6_ROUTE + "fd00 40\n")


# ------------------------------------------------------------------ rtnetlink parsing
def test_the_address_dump_carries_each_addresss_own_prefix() -> None:
    data = _newaddr("127.0.0.1", 8, 1) + _newaddr("172.18.0.5", 16, 2)
    data += _newaddr("172.18.9.9", 24, 2) + _newaddr("10.9.0.1", 32, 2, peer="10.9.0.2")
    data += _newaddr("fd00::5", 64, 2, family=10)  # IPv6 comes from if_inet6: skipped here
    found, done = netif.parse_ipv4_address_dump(data + DONE, 1)
    assert done
    assert [(i, str(a)) for i, a in found] == [
        (1, "127.0.0.1/8"),
        (2, "172.18.0.5/16"),
        (2, "172.18.9.9/24"),
        (2, "10.9.0.1/32"),  # IFA_LOCAL, not the point-to-point far end
    ]


def test_a_dump_split_over_reads_is_not_done_until_nlmsg_done() -> None:
    found, done = netif.parse_ipv4_address_dump(_newaddr("172.18.0.5", 16, 2), 1)
    assert not done and len(found) == 1
    assert netif.parse_ipv4_address_dump(DONE, 1) == ([], True)


@pytest.mark.parametrize(
    "data",
    [
        _newaddr("172.18.0.5", 16, 2)[:-3],  # truncated
        _newaddr("172.18.0.5", 16, 2)[:10],  # truncated header
        _nlmsg(2, struct.pack("=i", -1) + bytes(16)),  # NLMSG_ERROR
        _nlmsg(16, bytes(16)),  # RTM_NEWLINK: not what was asked for
        _nlmsg(20, struct.pack("=BBBBI", 2, 16, 0, 0, 2)),  # no address attribute
        _nlmsg(20, struct.pack("=BBBBI", 2, 33, 0, 0, 2) + _rtattr(2, bytes(4))),  # /33
        _nlmsg(20, struct.pack("=BBBBI", 2, 16, 0, 0, 2) + _rtattr(2, bytes(3))),  # 3 bytes
        _nlmsg(20, struct.pack("=BBBBI", 2, 16, 0, 0, 2) + struct.pack("=HH", 99, 2)),
        _nlmsg(20, struct.pack("=BBBBI", 2, 16, 0, 0, 2) + _rtattr(2, bytes(4)), seq=7),
    ],
)
def test_a_malformed_dump_raises(data: bytes) -> None:
    with pytest.raises(ValueError):
        netif.parse_ipv4_address_dump(data + DONE, 1)


@pytest.mark.skipif(sys.platform != "linux", reason="rtnetlink and /proc are Linux-only")
def test_the_live_dump_agrees_with_the_kernels_local_table() -> None:
    # The real socket code, against this namespace: every address rtnetlink reports is one the
    # kernel's fib_trie marks host LOCAL, and the other way round.
    dumped = {i.ip for _, i in netif._netlink_ipv4_addresses()}
    assert dumped == netif._ipv4_local_addresses(Path("/proc/net/fib_trie").read_text())


def _point_at(monkeypatch, tmp_path: Path) -> tuple[Path, Path, Path]:
    route, inet6, inet6_route = (tmp_path / n for n in ("route", "if_inet6", "ipv6_route"))
    monkeypatch.setattr(netif, "_ROUTE", route)
    monkeypatch.setattr(netif, "_IF_INET6", inet6)
    monkeypatch.setattr(netif, "_IPV6_ROUTE", inet6_route)
    monkeypatch.setattr(netif, "_netlink_ipv4_addresses", lambda: IPV4)
    netif._local_interfaces_at_startup.cache_clear()
    return route, inet6, inet6_route


def test_read_once(monkeypatch, tmp_path: Path) -> None:
    route, _inet6, _ = _point_at(monkeypatch, tmp_path)  # if_inet6 absent: no IPv6
    route.write_text(ROUTE)
    try:
        first = netif.local_interfaces()
        assert first is not None
        assert [str(n) for n in first.networks] == ["172.18.0.0/16", "172.30.5.0/24"]
        assert first.gateways == {_ip("172.18.0.1")}
        route.write_text("")  # changed later: still the startup answer
        assert netif.local_interfaces() == first
    finally:
        netif._local_interfaces_at_startup.cache_clear()


def _netlink_fails() -> list[tuple[int, ipaddress.IPv4Interface]]:
    raise OSError("netlink unavailable")


@pytest.mark.parametrize(
    "broken",
    [
        "netlink",
        "netlink_garbage",
        "route_missing",
        "route_malformed",
        "if_inet6_unreadable",
        "ipv6_route_missing",
        "ipv6_route_malformed",
    ],
)
def test_unreadable_or_unparsable_is_none(monkeypatch, tmp_path: Path, broken: str) -> None:
    route, inet6, inet6_route = _point_at(monkeypatch, tmp_path)
    route.write_text(ROUTE)
    inet6.write_text(IF_INET6)
    inet6_route.write_text(IPV6_ROUTE)
    if broken == "netlink":
        monkeypatch.setattr(netif, "_netlink_ipv4_addresses", _netlink_fails)
    elif broken == "netlink_garbage":
        monkeypatch.setattr(
            netif,
            "_netlink_ipv4_addresses",
            lambda: netif.parse_ipv4_address_dump(b"\x01\x02", 1)[0],
        )
    elif broken == "route_missing":
        route.unlink()
    elif broken == "route_malformed":
        route.write_text(ROUTE + "eth0 nope\n")
    elif broken == "if_inet6_unreadable":
        inet6.unlink()
        inet6.mkdir()  # exists but cannot be read as a file
    elif broken == "ipv6_route_missing":
        inet6_route.unlink()  # IPv6 addresses, but their gateways are unknown
    else:
        inet6_route.write_text("garbage\n")
    try:
        assert netif.local_interfaces() is None
    finally:
        netif._local_interfaces_at_startup.cache_clear()
