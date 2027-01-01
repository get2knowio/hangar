"""The container's own interfaces, for platform mode's ``local`` peers and Host check (spec 008).

Read from ``/proc`` (Linux, no dependency beyond the standard library): the non-loopback
addresses assigned to this network namespace and the networks they sit on. Loopback and IPv6
link-local are left out. Unreadable ⇒ ``None``, which the startup gate (G28) refuses when the
configuration needs it.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path

import pytest

import hangar.netif as netif

# Two attached Docker networks, plus an on-link route that holds no address of ours.
FIB_TRIE = """Main:
  +-- 0.0.0.0/0 3 0 5
     |-- 0.0.0.0
        /0 universe UNICAST
     +-- 127.0.0.0/8 2 0 2
        +-- 127.0.0.0/31 1 0 0
           |-- 127.0.0.0
              /8 host LOCAL
           |-- 127.0.0.1
              /32 host LOCAL
        |-- 127.255.255.255
           /32 link BROADCAST
     +-- 172.18.0.0/16 2 0 2
        |-- 172.18.0.0
           /16 link UNICAST
        |-- 172.18.0.5
           /32 host LOCAL
        |-- 172.18.255.255
           /32 link BROADCAST
     +-- 172.30.5.0/24 2 0 2
        |-- 172.30.5.0
           /24 link UNICAST
        |-- 172.30.5.9
           /32 host LOCAL
     |-- 192.168.77.0
        /24 link UNICAST
Local:
  +-- 0.0.0.0/0 3 0 5
     |-- 127.0.0.1
        /32 host LOCAL
     |-- 172.18.0.5
        /32 host LOCAL
     |-- 172.30.5.9
        /32 host LOCAL
"""

IF_INET6 = (
    "00000000000000000000000000000001 01 80 10 80       lo\n"
    "fe80000000000000004200fffeac1205 02 40 20 80     eth0\n"
    "fd000007000000000000000000000002 02 40 00 80     eth0\n"
)


def _ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    return ipaddress.ip_address(text)


def test_own_addresses_and_attached_networks() -> None:
    got = netif.read_local_interfaces(FIB_TRIE, IF_INET6)
    assert got.addresses == {_ip("172.18.0.5"), _ip("172.30.5.9"), _ip("fd00:7::2")}
    assert [str(n) for n in got.networks] == ["172.18.0.0/16", "172.30.5.0/24", "fd00:7::/64"]


def test_without_ipv6_only_ipv4_is_read() -> None:
    got = netif.read_local_interfaces(FIB_TRIE, None)
    assert [str(n) for n in got.networks] == ["172.18.0.0/16", "172.30.5.0/24"]


def test_loopback_only_is_empty() -> None:
    loopback = FIB_TRIE.split("     +-- 172.18.0.0/16")[0]
    got = netif.read_local_interfaces(loopback, IF_INET6.splitlines()[0])
    assert got.addresses == frozenset() and got.networks == ()


def test_read_once_from_proc(monkeypatch, tmp_path: Path) -> None:
    fib, inet6 = tmp_path / "fib_trie", tmp_path / "if_inet6"
    fib.write_text(FIB_TRIE)
    monkeypatch.setattr(netif, "_FIB_TRIE", fib)
    monkeypatch.setattr(netif, "_IF_INET6", inet6)  # absent: a kernel without IPv6
    netif._local_interfaces_at_startup.cache_clear()
    try:
        first = netif.local_interfaces()
        assert first is not None
        assert [str(n) for n in first.networks] == ["172.18.0.0/16", "172.30.5.0/24"]
        fib.write_text("")  # changed later: still the startup answer
        assert netif.local_interfaces() == first
    finally:
        netif._local_interfaces_at_startup.cache_clear()


@pytest.mark.parametrize("missing", ["fib_trie", "if_inet6_unreadable"])
def test_unreadable_is_none(monkeypatch, tmp_path: Path, missing: str) -> None:
    fib, inet6 = tmp_path / "fib_trie", tmp_path / "if_inet6"
    if missing == "fib_trie":
        inet6.write_text(IF_INET6)
    else:
        fib.write_text(FIB_TRIE)
        inet6.mkdir()  # exists but cannot be read as a file
    monkeypatch.setattr(netif, "_FIB_TRIE", fib)
    monkeypatch.setattr(netif, "_IF_INET6", inet6)
    netif._local_interfaces_at_startup.cache_clear()
    try:
        assert netif.local_interfaces() is None
    finally:
        netif._local_interfaces_at_startup.cache_clear()
