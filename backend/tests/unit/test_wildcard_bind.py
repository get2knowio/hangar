"""A wildcard bind is public exactly when an interface it covers is (Constitution III).

Hola and the Compose stack run Hangar in a container on a bridge network: ``0.0.0.0``
there covers loopback plus a private bridge address, and must start without
``HANGAR_ALLOW_PUBLIC_BIND`` in an authenticated mode. A namespace that holds a public
address, or one whose interfaces cannot be read, must still be refused.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

import hangar.config as config
import hangar.netif as netif
from hangar.config import Settings, StartupError, validate_startup

FERNET = Fernet.generate_key().decode()
PROXY_SECRET = "p" * 40
SESSION_SECRET = "s" * 40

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
Local:
  +-- 0.0.0.0/0 3 0 5
     |-- 127.0.0.1
        /32 host LOCAL
     |-- 172.18.0.5
        /32 host LOCAL
"""

IF_INET6 = (
    "00000000000000000000000000000001 01 80 10 80       lo\n"
    "fe80000000000000004200fffeac1205 02 40 20 80     eth0\n"
)


def _ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    return ipaddress.ip_address(text)


def test_reads_only_addresses_assigned_to_this_namespace() -> None:
    assert netif._ipv4_local_addresses(FIB_TRIE) == {_ip("127.0.0.1"), _ip("172.18.0.5")}
    assert netif._ipv6_addresses(IF_INET6) == {_ip("::1"), _ip("fe80::42:ff:feac:1205")}


def test_wildcard_addresses_from_proc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fib, inet6 = tmp_path / "fib_trie", tmp_path / "if_inet6"
    fib.write_text(FIB_TRIE)
    inet6.write_text(IF_INET6)
    monkeypatch.setattr(netif, "_FIB_TRIE", fib)
    monkeypatch.setattr(netif, "_IF_INET6", inet6)
    v4 = netif.wildcard_bind_addresses(_ip("0.0.0.0"))
    assert v4 == {_ip("127.0.0.1"), _ip("172.18.0.5")}
    both = netif.wildcard_bind_addresses(_ip("::"))
    assert both is not None and _ip("::1") in both and _ip("172.18.0.5") in both

    # No IPv6 in the kernel: nothing more to listen on.
    inet6.unlink()
    assert netif.wildcard_bind_addresses(_ip("::")) == v4
    # Interfaces unreadable: unknown, which the gate treats as public.
    fib.unlink()
    assert netif.wildcard_bind_addresses(_ip("0.0.0.0")) is None


def _container(monkeypatch: pytest.MonkeyPatch, *addresses: str | None) -> None:
    found = None if addresses == (None,) else {_ip(a) for a in addresses if a}
    monkeypatch.setattr(config, "wildcard_bind_addresses", lambda _ip: found)


def _oidc(**kw: object) -> Settings:
    base: dict[str, object] = dict(
        access_mode_select="oidc",
        forward_auth=None,
        host="0.0.0.0",
        oidc_issuer="https://idp.example.com",
        oidc_client_id="hangar",
        oidc_client_secret="client-secret",
        oidc_allowed_groups="admin",
        oidc_redirect_url="https://hangar.example.com/auth/callback",
        session_secret=SESSION_SECRET,
        secret_key=FERNET,
    )
    base.update(kw)
    return Settings(**base)


def _fa(**kw: object) -> Settings:
    base: dict[str, object] = dict(
        access_mode_select="forward-auth",
        forward_auth=None,
        host="0.0.0.0",
        forward_auth_allowed_user="alice",
        trusted_proxy_secret=PROXY_SECRET,
        secret_key=FERNET,
    )
    base.update(kw)
    return Settings(**base)


@pytest.mark.parametrize("make", [_oidc, _fa], ids=["oidc", "forward-auth"])
def test_authenticated_mode_starts_in_a_bridge_container(
    make: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Hola case: no opt-in, no public-bind warning."""
    _container(monkeypatch, "127.0.0.1", "172.18.0.5", "fe80::1")
    settings = make()  # type: ignore[operator]
    assert settings.binds_public is False
    assert settings.allow_public_bind is False
    assert not any("ALLOW_PUBLIC_BIND" in w for w in validate_startup(settings))


@pytest.mark.parametrize("make", [_oidc, _fa], ids=["oidc", "forward-auth"])
@pytest.mark.parametrize(
    "addresses",
    [("127.0.0.1", "172.18.0.5", "8.8.8.8"), ("::1", "2606:4700::1"), (None,)],
    ids=["public-ipv4", "public-ipv6", "unreadable"],
)
def test_authenticated_mode_refuses_a_wildcard_that_covers_a_public_interface(
    make: object, addresses: tuple[str | None, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    _container(monkeypatch, *addresses)
    settings = make()  # type: ignore[operator]
    assert settings.binds_public is True
    with pytest.raises(StartupError, match="HANGAR_ALLOW_PUBLIC_BIND"):
        validate_startup(settings)


def test_disabled_mode_still_needs_the_opt_in_in_a_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """disabled mode is loopback-only: a private bridge interface does not relax it."""
    _container(monkeypatch, "127.0.0.1", "172.18.0.5")
    settings = Settings(
        access_mode_select="disabled", forward_auth=None, host="0.0.0.0", secret_key=FERNET
    )
    with pytest.raises(StartupError, match="HANGAR_ALLOW_PUBLIC_BIND"):
        validate_startup(settings)
