"""The direct peer decides trust; the forwarded client keys the throttle (review of PR #308).

Behind a reverse proxy every connection comes from the proxy. Keyed on that address, the
failed-authentication throttle let any one client lock every agent user out for a minute with 30
bad bearers. ``HANGAR_FORWARDED_ALLOW_IPS`` names the proxies whose ``X-Forwarded-For`` is
believed, and the throttle keys on the client it names — while forward-auth's proxy trust
(``HANGAR_TRUSTED_PROXY_CIDR``) keeps reading the connection's own peer, because the header is
client-writable and, behind the proxy, the forwarded client is never the proxy.
"""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient
from starlette.requests import Request

from hangar.auth.agent_tokens import AUTH_FAILURE_LIMIT
from hangar.auth.client_address import DIRECT_PEER_KEY, client_address, direct_peer
from hangar.auth.forward_auth import _peer_trusted
from hangar.config import Settings
from tests.integration.agent_support import LiveHangar, agent_app, bearer

SERVICE_TOKEN = "svc-Tk_" + "7f3Q9xLm2Ra8" * 3
WHOAMI = "/api/v1/agent/whoami"
BAD = "svc-Tk_" + "0" * 36
PROXY = ("10.0.0.2", 443)


def _from(ip: str, token: str) -> dict[str, str]:
    return {**bearer(token), "X-Forwarded-For": ip}


def test_behind_an_allowed_proxy_one_client_cannot_lock_out_the_others(monkeypatch) -> None:
    with agent_app(
        monkeypatch,
        HANGAR_AGENT_SERVICE_TOKEN=SERVICE_TOKEN,
        HANGAR_FORWARDED_ALLOW_IPS="10.0.0.0/24",
    ) as c:
        proxy = TestClient(c.app, client=PROXY)
        for _ in range(AUTH_FAILURE_LIMIT):
            assert proxy.get(WHOAMI, headers=_from("198.51.100.9", BAD)).status_code == 401
        # The guesser is throttled ...
        r = proxy.get(WHOAMI, headers=_from("198.51.100.9", SERVICE_TOKEN))
        assert r.status_code == 429 and r.json()["detail"]["code"] == "rate_limited"
        # ... and another client behind the same proxy is not.
        assert proxy.get(WHOAMI, headers=_from("203.0.113.4", SERVICE_TOKEN)).status_code == 200
        # Neither is a request from the proxy's own address with no forwarded client.
        assert proxy.get(WHOAMI, headers=bearer(SERVICE_TOKEN)).status_code == 200


def test_x_forwarded_for_from_a_peer_not_allowed_is_ignored(monkeypatch) -> None:
    """The trade-off when the proxy is not listed: all its clients share one budget."""
    with agent_app(monkeypatch, HANGAR_AGENT_SERVICE_TOKEN=SERVICE_TOKEN) as c:  # default list
        proxy = TestClient(c.app, client=PROXY)
        for i in range(AUTH_FAILURE_LIMIT):
            # A guesser cannot escape the budget by inventing a new X-Forwarded-For each time.
            r = proxy.get(WHOAMI, headers=_from(f"198.51.100.{i}", BAD))
            assert r.status_code == 401
        r = proxy.get(WHOAMI, headers=_from("203.0.113.4", SERVICE_TOKEN))
        assert r.status_code == 429


def test_forward_auth_trust_reads_the_direct_peer_not_the_forwarded_client(monkeypatch) -> None:
    """With the proxy in both lists, its requests stay trusted and forged ones stay refused."""
    with agent_app(
        monkeypatch,
        HANGAR_ACCESS_MODE="forward-auth",
        HANGAR_FORWARD_AUTH_ALLOWED_USER="alice",
        HANGAR_TRUSTED_PROXY_CIDR="10.0.0.0/24",
        HANGAR_FORWARDED_ALLOW_IPS="*",
        HANGAR_AGENT_SERVICE_TOKEN=SERVICE_TOKEN,
    ) as c:
        proxy = TestClient(c.app, client=PROXY)
        ui = {"Remote-User": "alice", "X-Forwarded-For": "198.51.100.9"}
        # The proxy forwarding a client from outside the CIDR is still the trusted proxy.
        assert proxy.get("/api/v1/me", headers=ui).status_code == 200
        assert proxy.get(WHOAMI, headers=_from("198.51.100.9", SERVICE_TOKEN)).status_code == 200
        # A direct client naming the proxy's network in X-Forwarded-For is not — even with "*",
        # which believes every peer's header for the client address.
        attacker = TestClient(c.app, client=("198.51.100.9", 5555))
        forged = {"Remote-User": "alice", "X-Forwarded-For": "10.0.0.2"}
        assert attacker.get("/api/v1/me", headers=forged).status_code == 403
        r = attacker.get(WHOAMI, headers=_from("10.0.0.2", SERVICE_TOKEN))
        assert r.status_code == 403 and r.json()["detail"]["code"] == "untrusted_peer"


def test_the_scheme_follows_x_forwarded_proto_only_from_an_allowed_peer() -> None:
    seen: list[tuple[str, str | None, str]] = []

    async def app(scope, receive, send) -> None:  # noqa: ANN001 - a bare ASGI app
        req = Request(scope)
        seen.append((req.url.scheme, direct_peer(req), client_address(req)))
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    from hangar.auth.client_address import ClientAddressMiddleware

    wrapped = ClientAddressMiddleware(app, "10.0.0.2")
    headers = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "198.51.100.9"}
    TestClient(wrapped, client=PROXY).get("/", headers=headers)
    TestClient(wrapped, client=("10.0.0.3", 1)).get("/", headers=headers)
    assert seen == [
        ("https", "10.0.0.2", "198.51.100.9"),
        ("http", "10.0.0.3", "10.0.0.3"),
    ]


def test_peer_trust_uses_the_recorded_peer_when_the_client_was_rewritten() -> None:
    settings = Settings(access_mode_select="forward-auth", trusted_proxy_cidr="10.0.0.0/24")
    rewritten = Request(
        {"type": "http", "headers": [], "client": ("198.51.100.9", 1), DIRECT_PEER_KEY: "10.0.0.2"}
    )
    assert _peer_trusted(rewritten, settings) is True
    forged = Request(
        {"type": "http", "headers": [], "client": ("10.0.0.2", 1), DIRECT_PEER_KEY: "198.51.100.9"}
    )
    assert _peer_trusted(forged, settings) is False


def test_through_real_uvicorn_trust_and_throttle_see_different_addresses(monkeypatch) -> None:
    """End to end over a socket, with the launcher's uvicorn options (proxy_headers off).

    uvicorn's own proxy-header handling would have rewritten the client before the app ran, so
    a CIDR naming the proxy (here loopback) would have refused the proxy's own requests.
    """
    monkeypatch.setenv("HANGAR_AGENT_ACCESS", "true")
    monkeypatch.setenv("HANGAR_ACCESS_MODE", "forward-auth")
    monkeypatch.setenv("HANGAR_FORWARD_AUTH_ALLOWED_USER", "alice")
    monkeypatch.setenv("HANGAR_TRUSTED_PROXY_CIDR", "127.0.0.1/32")
    monkeypatch.setenv("HANGAR_FORWARDED_ALLOW_IPS", "127.0.0.1")
    monkeypatch.setenv("HANGAR_AGENT_SERVICE_TOKEN", SERVICE_TOKEN)
    from hangar.config import set_settings

    set_settings(Settings())
    with LiveHangar() as live, httpx.Client(base_url=live.url) as http:
        me = http.get("/api/v1/me", headers={"Remote-User": "alice", "X-Forwarded-For": "1.2.3.4"})
        assert me.status_code == 200, me.text
        for _ in range(AUTH_FAILURE_LIMIT):
            assert http.get(WHOAMI, headers=_from("198.51.100.9", BAD)).status_code == 401
        assert http.get(WHOAMI, headers=_from("198.51.100.9", SERVICE_TOKEN)).status_code == 429
        assert http.get(WHOAMI, headers=_from("203.0.113.4", SERVICE_TOKEN)).status_code == 200
