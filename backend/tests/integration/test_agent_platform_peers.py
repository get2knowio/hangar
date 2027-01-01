"""Platform mode answers the agent paths only to the platform's own network (spec 008 FR-004d).

Owner decision: with ``HANGAR_AGENT_AUTH=platform`` the app-specific endpoint should not answer
anyone but the platform. So (Constitution III — fail closed, no oracle):

- a request to ``/mcp`` or ``/api/v1/agent/`` (or ``/mcp/``, which the router would otherwise
  redirect to ``/mcp``) that is not the platform's gets exactly what a path Hangar does not
  have gets — same status, body and headers as an unknown path of the same shape and method,
  in every access mode, with and without the SPA mounted — even with the valid service token,
  before any token check, agent-access read or failure-throttle accounting;
- "not the platform's": a DIRECT peer outside ``HANGAR_AGENT_PLATFORM_PEERS`` (``local`` = the
  container's own attached networks), ``X-Forwarded-For`` never counting; a request carrying
  proxy-forwarding headers, unless ``HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED=true`` — and even
  then not from a peer that is also in ``HANGAR_FORWARDED_ALLOW_IPS`` or
  ``HANGAR_TRUSTED_PROXY_CIDR``; a Host header that is not one of the container's own
  addresses, unless ``HANGAR_AGENT_PLATFORM_HOST_CHECK=off``;
- startup refuses platform mode without the setting, a malformed or all-covering value in any
  mode, a ``local`` that resolves to nothing, and a Host check it cannot perform (G28);
- tokens mode is unchanged.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Any

import pytest
import structlog
from pydantic import ValidationError
from starlette.routing import Match

from hangar import netif
from hangar.auth.agent_tokens import SERVICE_TOKEN_ID, auth_failure_limiter
from hangar.auth.client_address import address_in, parse_address_list
from hangar.auth.platform_peers import FORWARDING_HEADERS, UNROUTED_SEGMENT
from hangar.config import Settings, StartupError, validate_startup
from tests.integration.agent_support import (
    SELF_ADDRESS,
    SELF_HOST,
    SELF_INTERFACES,
    agent_app,
    bearer,
    fake_interfaces,
    issue,
)
from tests.integration.test_mcp_http import ALL_TOOLS, rpc, tools_list

SERVICE_TOKEN = "svc-Tk_" + "7f3Q9xLm2Ra8" * 3
PLATFORM_NET = "10.20.0.0/24"
PLATFORM_PEER = "10.20.0.7"
OUTSIDER = "203.0.113.9"
PLATFORM = {
    "HANGAR_AGENT_SERVICE_TOKEN": SERVICE_TOKEN,
    "HANGAR_AGENT_AUTH": "platform",
    "HANGAR_AGENT_PLATFORM_PEERS": PLATFORM_NET,
}
SVC = bearer(SERVICE_TOKEN)
WHOAMI = "/api/v1/agent/whoami"
RESOLVE = "/api/v1/agent/resolve"
MCP = "/mcp"
# A path no route serves, of the agent API's shape.
NOWHERE = "/api/v1/no-such-route"
# Every header platform mode treats as a relay of someone else's request.
FORWARDING = {
    "X-Forwarded-For": "198.51.100.4",
    "X-Forwarded-Host": "hangar.example.com",
    "X-Forwarded-Proto": "https",
    "X-Forwarded-Port": "443",
    "X-Forwarded-Prefix": "/hangar",
    "X-Forwarded-Server": "traefik",
    "Forwarded": "for=198.51.100.4",
    "X-Real-IP": "198.51.100.4",
    "Via": "1.1 traefik",
    "CF-Connecting-IP": "198.51.100.4",
    "True-Client-IP": "198.51.100.4",
    "X-Client-IP": "198.51.100.4",
    "X-Cluster-Client-IP": "198.51.100.4",
    "Fastly-Client-IP": "198.51.100.4",
}
# The agent paths (and the alias the router would redirect), each with an unknown path of the
# same shape: under /api/v1/ for the agent API, at the root for /mcp, trailing slash kept.
AGENT_PATHS = {
    MCP: "/no-such-route",
    "/mcp/": "/no-such-route/",
    WHOAMI: NOWHERE,
    RESOLVE: NOWHERE,
    "/api/v1/agent/whoami/": NOWHERE + "/",
    "/api/v1/agent/repos/gh-main/get2know-web/findings": NOWHERE,
}
METHODS = ("GET", "POST", "HEAD")
OIDC = {
    "HANGAR_ACCESS_MODE": "oidc",
    "HANGAR_OIDC_ISSUER": "https://idp.example",
    "HANGAR_OIDC_CLIENT_ID": "hangar",
    "HANGAR_OIDC_CLIENT_SECRET": "c" * 32,
    "HANGAR_OIDC_ALLOWED_USERS": "paul@example.com",
    "HANGAR_SESSION_SECRET": "s" * 40,
}
FORWARD_AUTH = {
    "HANGAR_ACCESS_MODE": "forward-auth",
    "HANGAR_FORWARD_AUTH_ALLOWED_USER": "paul",
    "HANGAR_TRUSTED_PROXY_SECRET": "p" * 40,
}
PROXY = {"X-Hangar-Proxy-Secret": "p" * 40}


@pytest.fixture(autouse=True)
def _own_interfaces(monkeypatch) -> None:
    # The startup gate reads the container's interfaces in platform mode: never the test
    # host's /proc (agent_app installs the same fake for the app itself).
    fake_interfaces(monkeypatch, SELF_INTERFACES)


def _shape(r: Any) -> tuple[int, bytes, list[tuple[str, str]]]:
    return r.status_code, r.content, sorted(r.headers.multi_items())


def _call(c: Any, method: str, path: str, headers: dict[str, str]) -> Any:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    return c.request(method, path, headers=headers, json=body, follow_redirects=False)


def _assert_all_unknown(c: Any, headers: dict[str, str], *, label: str = "") -> None:
    """Every agent path, every method: exactly what the same-shaped unknown path gets."""
    for path, unknown in AGENT_PATHS.items():
        for method in METHODS:
            expected = _shape(_call(c, method, unknown, headers))
            assert _shape(_call(c, method, path, headers)) == expected, (label, method, path)


def _unknown(c: Any, method: str) -> tuple[int, bytes, list[tuple[str, str]]]:
    return _shape(c.request(method, NOWHERE, headers=SVC, json={}))


def _agent_requests(c: Any, headers: dict[str, str]) -> dict[str, Any]:
    """One GET and one POST on each agent path."""
    return {
        "GET /mcp": c.get(MCP, headers=headers),
        "POST /mcp": rpc(c, "tools/list", headers=headers),
        "GET /api/v1/agent/whoami": c.get(WHOAMI, headers=headers),
        "POST /api/v1/agent/resolve": c.post(
            RESOLVE, headers=headers, json={"remote_url": "https://github.com/o/r.git"}
        ),
    }


@pytest.fixture
def spa_dir(tmp_path: Path) -> str:
    (tmp_path / "index.html").write_text("<!doctype html><title>Hangar</title>")
    (tmp_path / "assets").mkdir()
    return str(tmp_path)


# ------------------------------------- outsiders get exactly an unknown path's answer
@pytest.mark.parametrize("spa", [False, True], ids=["api-only", "spa-mounted"])
@pytest.mark.parametrize(
    ("mode", "extra_headers"),
    [
        ({"HANGAR_ACCESS_MODE": "disabled"}, {}),
        (OIDC, {}),
        (FORWARD_AUTH, {}),  # not the proxy: forward-auth's 403
        (FORWARD_AUTH, PROXY),  # the proxy, no identity: forward-auth's 401
        (FORWARD_AUTH, {**PROXY, "Remote-User": "paul"}),  # the operator, through the proxy
    ],
    ids=["disabled", "oidc", "forward-auth", "forward-auth-proxy", "forward-auth-operator"],
)
@pytest.mark.parametrize("credential", ["service token", "none"])
def test_an_outsider_gets_exactly_an_unknown_paths_answer(
    monkeypatch, spa: bool, mode: dict[str, str], extra_headers: dict[str, str], credential: str,
    spa_dir: str,
) -> None:  # fmt: skip
    env = {**PLATFORM, **mode, **({"HANGAR_STATIC_DIR": spa_dir} if spa else {})}
    headers = {**(SVC if credential == "service token" else {}), **extra_headers}
    with agent_app(monkeypatch, peer=OUTSIDER, **env) as c:
        _assert_all_unknown(c, headers)


def test_the_comparison_is_not_vacuous(monkeypatch, spa_dir: str) -> None:
    # The unknown-path answers really do differ by mode and SPA: a fixed 404 would fail the
    # equality test above in every row but disabled/api-only.
    answers = set()
    for env in (
        {"HANGAR_ACCESS_MODE": "disabled"},
        {"HANGAR_ACCESS_MODE": "disabled", "HANGAR_STATIC_DIR": spa_dir},
        OIDC,
        FORWARD_AUTH,
    ):
        with agent_app(monkeypatch, peer=OUTSIDER, **PLATFORM, **env) as c:
            answers.add((c.get("/no-such-route").status_code, c.post(NOWHERE).status_code))
    assert answers == {(404, 404), (200, 405), (401, 401), (403, 403)}


def test_no_route_serves_the_unrouted_path(monkeypatch) -> None:
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        routes = c.app.router.routes  # type: ignore[attr-defined]
        for path in (f"/{UNROUTED_SEGMENT}", f"/api/v1/{UNROUTED_SEGMENT}"):
            for candidate in (path, path + "/"):
                for method in ("GET", "POST"):
                    scope = {"type": "http", "path": candidate, "method": method}
                    assert all(r.matches(scope)[0] is Match.NONE for r in routes), candidate


def test_an_outsiders_slash_variant_is_not_redirected(monkeypatch) -> None:
    with agent_app(monkeypatch, peer=OUTSIDER, **PLATFORM) as c:
        for method in ("GET", "POST"):
            r = _call(c, method, "/mcp/", SVC)
            assert r.status_code == 404 and "location" not in r.headers
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        # The platform gets the router's ordinary redirect, as before.
        assert _call(c, "POST", "/mcp/", SVC).status_code == 307


def test_the_platforms_peer_with_the_service_token_is_served(monkeypatch) -> None:
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        r = c.get(WHOAMI, headers=SVC)
        assert r.status_code == 200 and r.json()["token_id"] == SERVICE_TOKEN_ID
        assert tools_list(c, SERVICE_TOKEN) == ALL_TOOLS[:3]
        # The ordinary refusals are back for the platform: no token is a 401, GET /mcp a 405.
        assert c.get(WHOAMI).status_code == 401
        assert c.get(MCP, headers=SVC).status_code == 405


@pytest.mark.parametrize("peer", ["10.20.0.1", "10.20.0.254", "::ffff:10.20.0.7"])
def test_every_address_of_the_platform_network_is_served(monkeypatch, peer: str) -> None:
    with agent_app(monkeypatch, peer=peer, **PLATFORM) as c:
        assert c.get(WHOAMI, headers=SVC).status_code == 200


@pytest.mark.parametrize("peer", ["10.20.1.7", "127.0.0.1", "::1", "testclient"])
def test_any_other_peer_is_refused(monkeypatch, peer: str) -> None:
    with agent_app(monkeypatch, peer=peer, **PLATFORM) as c:
        assert _shape(c.get(WHOAMI, headers=SVC)) == _unknown(c, "GET")


@pytest.mark.parametrize("allow_forwarded", ["false", "true"])
def test_x_forwarded_for_never_makes_a_peer_the_platform(monkeypatch, allow_forwarded) -> None:
    # The outsider is even a proxy whose X-Forwarded-For Hangar believes for the client address
    # (so the client address IS the platform's), and forwarding headers may be allowed.
    env = {
        **PLATFORM,
        "HANGAR_FORWARDED_ALLOW_IPS": OUTSIDER,
        "HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED": allow_forwarded,
    }
    with agent_app(monkeypatch, peer=OUTSIDER, **env) as c:
        r = c.get(WHOAMI, headers={**SVC, "X-Forwarded-For": PLATFORM_PEER})
        assert _shape(r) == _unknown(c, "GET")


def test_operator_routes_are_not_affected(monkeypatch) -> None:
    with agent_app(monkeypatch, peer=OUTSIDER, host="hangar.example.com", **PLATFORM) as c:
        s = c.get("/api/v1/access/agent-access")
        assert s.status_code == 200
        assert s.json()["platform_peers_configured"] is True
        assert "10.20" not in s.text  # the addresses are never shown


def test_behind_forward_auth_the_platform_still_passes_the_proxy_trust(monkeypatch) -> None:
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM, **FORWARD_AUTH) as c:
        r = c.get(WHOAMI, headers=SVC)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "untrusted_peer"
        assert c.get(WHOAMI, headers={**SVC, **PROXY}).status_code == 200


# ---------------------------------------------- nothing is consulted for an outsider
def test_outsiders_cost_no_throttle_no_switch_read_and_no_token_check(monkeypatch) -> None:
    from hangar.auth import agent_tokens, forward_auth
    from hangar.services import agent_access

    monkeypatch.setattr(auth_failure_limiter, "limit", 3)
    auth_failure_limiter.reset()
    with agent_app(monkeypatch, peer=OUTSIDER, **PLATFORM) as c:
        calls: list[str] = []

        async def resolve(*a: Any, **k: Any) -> Any:
            calls.append("agent-access read")
            raise AssertionError("agent access read for an outsider")

        async def authenticate(*a: Any, **k: Any) -> Any:
            calls.append("token check")
            raise AssertionError("token checked for an outsider")

        monkeypatch.setattr(agent_access, "resolve", resolve)
        monkeypatch.setattr(forward_auth, "authenticate", authenticate)
        monkeypatch.setattr(agent_tokens, "authenticate", authenticate)
        for _ in range(10):
            for r in _agent_requests(c, bearer("hgr_at_000000000000_" + "A" * 43)).values():
                assert r.status_code == 404
        assert calls == []
        assert auth_failure_limiter._windows == {}
    auth_failure_limiter.reset()


def test_outsiders_cannot_spend_the_platforms_failure_budget(monkeypatch) -> None:
    monkeypatch.setattr(auth_failure_limiter, "limit", 3)
    auth_failure_limiter.reset()
    # The outsider is a peer whose X-Forwarded-For Hangar believes, and it names the platform:
    # the failure throttle is keyed on that client address, so counting these would 429 the
    # platform's own service token.
    env = {**PLATFORM, "HANGAR_FORWARDED_ALLOW_IPS": OUTSIDER}
    with agent_app(monkeypatch, peer=OUTSIDER, **env) as c:
        for _ in range(10):
            r = c.get(WHOAMI, headers={**bearer("wrong"), "X-Forwarded-For": PLATFORM_PEER})
            assert r.status_code == 404
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        assert c.get(WHOAMI, headers=SVC).status_code == 200
    auth_failure_limiter.reset()


def test_an_outsider_is_logged_as_an_unknown_path_would_be(monkeypatch) -> None:
    from hangar.auth import platform_peers

    class Recorder:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str, dict[str, Any]]] = []

        def __getattr__(self, level: str) -> Any:
            return lambda event, **kw: self.calls.append((level, event, kw))

    recorder = Recorder()
    monkeypatch.setattr(platform_peers, "log", recorder)
    with agent_app(monkeypatch, peer=OUTSIDER, **PLATFORM) as c:
        with structlog.testing.capture_logs() as logs:
            _agent_requests(c, SVC)
            c.get(WHOAMI, headers={**SVC, "X-Real-IP": "198.51.100.4"})
        # Nothing above debug anywhere mentions the outsider (an unknown path logs nothing in
        # disabled mode) …
        assert [e for e in logs if OUTSIDER in str(e)] == []
    # … and the refusal itself is recorded at debug, with the peer, once per request.
    assert {level for level, _, _ in recorder.calls} == {"debug"}
    assert len(recorder.calls) == 5
    assert all(kw["peer"] == OUTSIDER for _, _, kw in recorder.calls)


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def __getattr__(self, level: str) -> Any:
        return lambda event, **kw: self.calls.append((level, event, kw))

    def infos(self) -> list[dict[str, Any]]:
        return [kw for level, _, kw in self.calls if level == "info"]


def test_a_host_refusal_is_logged_at_info_at_most_once_a_minute(monkeypatch) -> None:
    from hangar.auth import platform_peers

    recorder = _Recorder()
    monkeypatch.setattr(platform_peers, "log", recorder)
    clock = [1000.0]
    monkeypatch.setattr(platform_peers.time, "monotonic", lambda: clock[0])
    with agent_app(monkeypatch, peer=PLATFORM_PEER, host="hangar-backend:8000", **PLATFORM) as c:
        for _ in range(5):
            assert _shape(c.get(WHOAMI, headers=SVC)) == _unknown(c, "GET")
        [first] = recorder.infos()
        assert first["peer"] == PLATFORM_PEER
        assert first["host"] == "hangar-backend:8000"
        assert "HANGAR_AGENT_PLATFORM_HOST_CHECK=off" in first["hint"]
        assert SERVICE_TOKEN not in str(recorder.calls)
        clock[0] += platform_peers.HOST_REFUSAL_LOG_INTERVAL - 1
        c.get(WHOAMI, headers=SVC)
        assert len(recorder.infos()) == 1
        clock[0] += 1
        c.get(WHOAMI, headers=SVC)
        assert len(recorder.infos()) == 2
    # Every refusal still has its debug line.
    assert sum(1 for level, e, _ in recorder.calls if level == "debug") == 7


def test_the_logged_host_is_sanitized_and_truncated(monkeypatch) -> None:
    from hangar.auth import platform_peers

    recorder = _Recorder()
    monkeypatch.setattr(platform_peers, "log", recorder)
    host = "evil\x1b[31m" + "a" * 200
    with agent_app(monkeypatch, peer=PLATFORM_PEER, host="x.example", **PLATFORM) as c:
        c.get(WHOAMI, headers={**SVC, "Host": host})
    [logged] = recorder.infos()
    assert "\x1b" not in logged["host"] and logged["host"].startswith("evil?[31m")
    assert len(logged["host"]) == platform_peers._HOST_LOG_MAX + 1 and logged["host"][-1] == "…"


def test_outsider_and_forwarded_refusals_are_not_logged_at_info(monkeypatch) -> None:
    from hangar.auth import platform_peers

    recorder = _Recorder()
    monkeypatch.setattr(platform_peers, "log", recorder)
    with agent_app(monkeypatch, peer=OUTSIDER, host="hangar.example.com", **PLATFORM) as c:
        c.get(WHOAMI, headers=SVC)
    with agent_app(monkeypatch, peer=PLATFORM_PEER, host="hangar.example.com", **PLATFORM) as c:
        c.get(WHOAMI, headers={**SVC, "X-Forwarded-For": "198.51.100.4"})
    assert recorder.infos() == [] and len(recorder.calls) == 2


# ------------------------------------------------------ proxy-forwarding headers
def test_the_forwarding_header_list_is_what_this_suite_checks() -> None:
    assert sorted(h.lower() for h in FORWARDING) == sorted(FORWARDING_HEADERS)


@pytest.mark.parametrize("header", sorted(FORWARDING))
def test_a_relayed_request_from_the_platform_network_is_unknown(monkeypatch, header: str) -> None:
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        _assert_all_unknown(c, {**SVC, header: FORWARDING[header]}, label=header)
        assert c.get(WHOAMI, headers=SVC).status_code == 200


@pytest.mark.parametrize("header", sorted(FORWARDING))
def test_the_opt_in_admits_forwarding_headers_from_the_platform(monkeypatch, header: str) -> None:
    env = {**PLATFORM, "HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED": "true"}
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **env) as c:
        assert c.get(WHOAMI, headers={**SVC, header: FORWARDING[header]}).status_code == 200


@pytest.mark.parametrize(
    "proxy_env",
    [
        {"HANGAR_FORWARDED_ALLOW_IPS": PLATFORM_PEER},
        {"HANGAR_FORWARDED_ALLOW_IPS": "10.20.0.0/16"},
        {"HANGAR_FORWARDED_ALLOW_IPS": "*"},
        {"HANGAR_TRUSTED_PROXY_CIDR": "10.20.0.0/28"},
    ],
)
def test_even_opted_in_a_reverse_proxy_peer_may_not_relay(monkeypatch, proxy_env) -> None:
    env = {**PLATFORM, "HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED": "true", **proxy_env}
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **env) as c:
        r = c.get(WHOAMI, headers={**SVC, "X-Forwarded-For": "198.51.100.4"})
        assert _shape(r) == _unknown(c, "GET")
        # Without the headers the platform peer is still served.
        assert c.get(WHOAMI, headers=SVC).status_code == 200


# ------------------------------------------------------------------- the Host check
@pytest.mark.parametrize("host", [SELF_HOST, SELF_ADDRESS, f"{SELF_ADDRESS}:65535"])
def test_a_host_naming_the_containers_own_address_is_served(monkeypatch, host: str) -> None:
    with agent_app(monkeypatch, peer=PLATFORM_PEER, host=host, **PLATFORM) as c:
        assert c.get(WHOAMI, headers=SVC).status_code == 200
        assert tools_list(c, SERVICE_TOKEN) == ALL_TOOLS[:3]


@pytest.mark.parametrize("host", [f"[::ffff:{SELF_ADDRESS}]:8000", f"[::ffff:{SELF_ADDRESS}]"])
def test_an_ipv4_mapped_host_is_its_ipv4_address(monkeypatch, host: str) -> None:
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        assert c.get(WHOAMI, headers={**SVC, "Host": host}).status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "hangar.example.com",  # what a reverse proxy relaying a public request sends
        "hangar.example.com:443",
        "10.20.0.3:8000",  # another address on the same network
        "127.0.0.1:8000",
        "localhost:8000",
        f"{SELF_ADDRESS}.nip.io",
        "testserver",
    ],
)
def test_any_other_host_is_unknown(monkeypatch, host: str) -> None:
    with agent_app(monkeypatch, peer=PLATFORM_PEER, host=host, **PLATFORM) as c:
        _assert_all_unknown(c, SVC, label=host)


@pytest.mark.parametrize(
    "host",
    [
        f"{SELF_ADDRESS}:http",
        f"{SELF_ADDRESS}:",
        f"{SELF_ADDRESS}:8000:1",
        "010.020.000.002",
        f"[{SELF_ADDRESS}]:8000",
        "::ffff:10.20.0.2",  # an unbracketed IPv6 literal is not a Host value
        "[::ffff:10.20.0.2",
        "[::ffff:10.20.0.2]8000",
        "[::ffff:10.20.0.2]:",
        "",
        " ",
    ],
)
def test_malformed_host_values_are_unknown(monkeypatch, host: str) -> None:
    # Values no URL can carry, sent as the raw header.
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        r = c.get(WHOAMI, headers={**SVC, "Host": host})
        assert _shape(r) == _unknown(c, "GET"), host


def test_several_host_headers_are_unknown(monkeypatch) -> None:
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        r = c.get(WHOAMI, headers=[*SVC.items(), ("Host", SELF_HOST), ("Host", SELF_HOST)])
        assert _shape(r) == _unknown(c, "GET")


def test_the_host_check_can_be_turned_off(monkeypatch) -> None:
    env = {**PLATFORM, "HANGAR_AGENT_PLATFORM_HOST_CHECK": "off"}
    with agent_app(monkeypatch, peer=PLATFORM_PEER, host="hangar.example.com", **env) as c:
        assert c.get(WHOAMI, headers=SVC).status_code == 200
        # The peer and forwarding-header rules still apply.
        r = c.get(WHOAMI, headers={**SVC, "X-Forwarded-For": "198.51.100.4"})
        assert _shape(r) == _unknown(c, "GET")
    with agent_app(monkeypatch, peer=OUTSIDER, host="hangar.example.com", **env) as c:
        assert _shape(c.get(WHOAMI, headers=SVC)) == _unknown(c, "GET")


def test_tokens_mode_ignores_the_host(monkeypatch) -> None:
    env = {**PLATFORM, "HANGAR_AGENT_AUTH": "tokens"}
    with agent_app(monkeypatch, peer=OUTSIDER, host="hangar.example.com", **env) as c:
        assert c.get(WHOAMI, headers=SVC).status_code == 200


# -------------------------------------------------- HANGAR_AGENT_PLATFORM_PEERS=local
TWO_NETWORKS = netif.LocalInterfaces(
    addresses=frozenset({ipaddress.ip_address(SELF_ADDRESS), ipaddress.ip_address("fd00:7::2")}),
    networks=(ipaddress.ip_network(PLATFORM_NET), ipaddress.ip_network("fd00:7::/64")),
    gateways=frozenset({ipaddress.ip_address("10.20.0.1"), ipaddress.ip_address("fd00:7::1")}),
)
# The bridge gateway: on Docker it is the host, and docker-proxy forwards a published port
# from it on behalf of any process there, each writing its own Host.
GATEWAY = "10.20.0.1"


@pytest.mark.parametrize("value", ["local", "LOCAL", " local ", "local,192.168.5.0/24"])
def test_local_is_the_containers_own_networks(monkeypatch, value: str) -> None:
    env = {**PLATFORM, "HANGAR_AGENT_PLATFORM_PEERS": value}
    for peer in ("10.20.0.7", "10.20.0.254", "fd00:7::99", "::ffff:10.20.0.7"):
        with agent_app(monkeypatch, peer=peer, interfaces=TWO_NETWORKS, **env) as c:
            assert c.get(WHOAMI, headers=SVC).status_code == 200, peer
    for peer in ("10.20.1.7", "fd00:8::1", "127.0.0.1", OUTSIDER):
        with agent_app(monkeypatch, peer=peer, interfaces=TWO_NETWORKS, **env) as c:
            assert _shape(c.get(WHOAMI, headers=SVC)) == _unknown(c, "GET"), peer
    with agent_app(monkeypatch, peer="192.168.5.9", interfaces=TWO_NETWORKS, **env) as c:
        expected = 200 if "192.168.5.0/24" in value else 404
        assert c.get(WHOAMI, headers=SVC).status_code == expected


@pytest.mark.parametrize("peer", [GATEWAY, "fd00:7::1", f"::ffff:{GATEWAY}"])
def test_local_leaves_out_the_networks_gateways(monkeypatch, peer: str) -> None:
    # A host-local client through the published port arrives from the gateway with a Host it
    # wrote itself — the container's own address passes rule 3, so only rule 1 can stop it.
    env = {**PLATFORM, "HANGAR_AGENT_PLATFORM_PEERS": "local"}
    with agent_app(monkeypatch, peer=peer, interfaces=TWO_NETWORKS, **env) as c:
        _assert_all_unknown(c, SVC, label=peer)
        assert _shape(c.get(WHOAMI, headers=SVC)) == _unknown(c, "GET")


def test_an_explicitly_listed_gateway_is_still_admitted(monkeypatch) -> None:
    # The exclusion is what 'local' means; an operator who names the network gets the network.
    for value in (PLATFORM_NET, f"local,{GATEWAY}/32"):
        env = {**PLATFORM, "HANGAR_AGENT_PLATFORM_PEERS": value}
        with agent_app(monkeypatch, peer=GATEWAY, interfaces=TWO_NETWORKS, **env) as c:
            assert c.get(WHOAMI, headers=SVC).status_code == 200, value


def test_local_keeps_a_relaying_proxy_on_the_same_network_out(monkeypatch) -> None:
    # A reverse proxy on the container's own network IS inside 'local'. What keeps it out is
    # what it sends: the public hostname as Host, and X-Forwarded-For.
    env = {**PLATFORM, "HANGAR_AGENT_PLATFORM_PEERS": "local"}
    proxy = "10.20.0.9"
    with agent_app(monkeypatch, peer=proxy, host="hangar.example.com", **env) as c:
        _assert_all_unknown(c, SVC, label="public host")
        _assert_all_unknown(c, {**SVC, "X-Forwarded-For": "198.51.100.4"}, label="both")
    with agent_app(monkeypatch, peer=proxy, **env) as c:
        _assert_all_unknown(c, {**SVC, "X-Forwarded-For": "198.51.100.4"}, label="xff only")


def test_local_and_the_host_check_are_logged_at_startup(monkeypatch) -> None:
    import hangar.main as main

    calls: list[tuple[str, str, dict[str, Any]]] = []

    class Recorder:
        def __getattr__(self, level: str) -> Any:
            return lambda event, **kw: calls.append((level, event, kw))

    monkeypatch.setattr(main, "log", Recorder())
    env = {**PLATFORM, "HANGAR_AGENT_PLATFORM_PEERS": "local,192.168.5.0/24"}
    with agent_app(monkeypatch, peer=PLATFORM_PEER, interfaces=TWO_NETWORKS, **env):
        pass
    assert [c for c in calls if c[1] == "agent.platform_network"] == [
        (
            "info",
            "agent.platform_network",
            {
                "local_networks": ["10.20.0.0/24", "fd00:7::/64"],
                "local_gateways_excluded": ["10.20.0.1", "fd00:7::1"],
                "own_addresses": ["10.20.0.2", "fd00:7::2"],
            },
        )
    ]
    assert SERVICE_TOKEN not in str(calls)
    # Neither in use (tokens mode, or host check off without 'local'): nothing to log.
    calls.clear()
    env = {**PLATFORM, "HANGAR_AGENT_PLATFORM_HOST_CHECK": "off"}
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **env):
        pass
    assert [c for c in calls if c[1] == "agent.platform_network"] == []


@pytest.mark.parametrize(
    ("interfaces", "reason"),
    [
        (None, "could not be read"),
        (netif.LocalInterfaces(addresses=frozenset(), networks=()), "names nothing"),
    ],
)
def test_local_that_resolves_to_nothing_refuses_to_start(
    monkeypatch, interfaces: netif.LocalInterfaces | None, reason: str
) -> None:
    fake_interfaces(monkeypatch, interfaces)
    monkeypatch.setenv("HANGAR_AGENT_PLATFORM_HOST_CHECK", "off")  # this refusal alone
    for mode in ("platform", "tokens"):
        with pytest.raises(StartupError) as exc:
            validate_startup(_settings(agent_auth_select=mode, agent_platform_peers="local"))
        assert "HANGAR_AGENT_PLATFORM_PEERS names 'local'" in str(exc.value)
        assert reason in str(exc.value)


# -------------------------------------------------------------- tokens mode is unchanged
def test_tokens_mode_answers_every_peer_as_before(monkeypatch) -> None:
    env = {"HANGAR_AGENT_SERVICE_TOKEN": SERVICE_TOKEN, "HANGAR_AGENT_PLATFORM_PEERS": PLATFORM_NET}
    with agent_app(monkeypatch, peer=OUTSIDER, **env) as c:
        token, _ = issue(c, ["gh-main"])
        headers = {**bearer(token), **FORWARDING}
        assert c.get(WHOAMI, headers=headers).status_code == 200
        assert c.get(WHOAMI, headers={**SVC, **FORWARDING}).status_code == 200
        assert tools_list(c, token) == ALL_TOOLS[:3]
        r = c.get(WHOAMI)
        assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_token"
    monkeypatch.delenv("HANGAR_AGENT_PLATFORM_PEERS")
    with agent_app(monkeypatch, peer=OUTSIDER) as c:
        assert c.get("/api/v1/access/agent-access").json()["platform_peers_configured"] is False


# ------------------------------------------------------------------ startup gate (G28)
def _settings(**kw: Any) -> Settings:
    from cryptography.fernet import Fernet

    base: dict[str, Any] = dict(
        access_mode_select="disabled",
        forward_auth=None,
        host="127.0.0.1",
        secret_key=Fernet.generate_key().decode(),
        agent_service_token=SERVICE_TOKEN,
    )
    base.update(kw)
    return Settings(**base)


@pytest.mark.parametrize("value", [None, ""])
def test_platform_mode_without_peers_refuses_to_start(value: str | None) -> None:
    with pytest.raises(StartupError) as exc:
        validate_startup(_settings(agent_auth_select="platform", agent_platform_peers=value))
    msg = str(exc.value)
    assert "HANGAR_AGENT_AUTH=platform requires HANGAR_AGENT_PLATFORM_PEERS" in msg
    assert SERVICE_TOKEN not in msg


@pytest.mark.parametrize(
    "value",
    ["*", "10.20.0.0/24,*", "10.20.0.7/24", "not-an-address", "10.20.0.0/33", "0.0.0.0/0", "::/0",
     "10.20.0.7,", " , ", "local,", "local,*", "locals", "local,nope",
     # everything, spelled in pieces or through IPv4-mapped IPv6
     "0.0.0.0/1,128.0.0.0/1", "::/1,8000::/1", "::ffff:0:0/96", "::/64", "::/80",
     "::ffff:0.0.0.0/97,::ffff:128.0.0.0/97", "0.0.0.0/1,::ffff:128.0.0.0/97",
     "local,0.0.0.0/1,128.0.0.0/1"],
)  # fmt: skip
@pytest.mark.parametrize("mode", ["platform", "tokens"])
def test_a_malformed_peer_list_refuses_to_start_in_any_mode(value: str, mode: str) -> None:
    with pytest.raises(StartupError) as exc:
        validate_startup(_settings(agent_auth_select=mode, agent_platform_peers=value))
    msg = str(exc.value)
    assert "HANGAR_AGENT_PLATFORM_PEERS" in msg
    assert SERVICE_TOKEN not in msg


@pytest.mark.parametrize(
    ("value", "networks"),
    [
        ("10.20.0.7", ["10.20.0.7/32"]),
        ("10.20.0.0/24, fd00::/64", ["10.20.0.0/24", "fd00::/64"]),
        (" 192.168.4.2 ,192.168.5.0/24 ", ["192.168.4.2/32", "192.168.5.0/24"]),
        # IPv4-mapped entries are read as the IPv4 they map
        ("::ffff:10.20.0.7", ["10.20.0.7/32"]),
        ("::ffff:10.20.0.0/120", ["10.20.0.0/24"]),
        ("0.0.0.0/1", ["0.0.0.0/1"]),  # half of everything is still a choice
        ("local", [PLATFORM_NET]),
        ("192.168.5.0/24,Local", ["192.168.5.0/24", PLATFORM_NET]),
    ],
)
def test_accepted_peer_lists(value: str, networks: list[str]) -> None:
    s = _settings(agent_auth_select="platform", agent_platform_peers=value)
    validate_startup(s)
    assert [str(n) for n in s.agent_platform_peer_networks] == networks


def test_a_list_covering_everything_matches_nothing_even_past_the_gate() -> None:
    s = _settings(agent_auth_select="platform", agent_platform_peers="0.0.0.0/1,128.0.0.0/1")
    assert s.agent_platform_peer_networks == []


def test_tokens_mode_needs_no_peers() -> None:
    validate_startup(_settings(agent_auth_select="tokens"))
    validate_startup(_settings(agent_auth_select=None, agent_service_token=None))


@pytest.mark.parametrize(
    ("value", "on"),
    [(None, True), ("", True), ("self", True), (" SELF ", True), ("off", False), ("Off", False)],
)
def test_accepted_host_check_values(monkeypatch, value: str | None, on: bool) -> None:
    if value is None:
        monkeypatch.delenv("HANGAR_AGENT_PLATFORM_HOST_CHECK", raising=False)
    else:
        monkeypatch.setenv("HANGAR_AGENT_PLATFORM_HOST_CHECK", value)
    s = _settings(agent_auth_select="platform", agent_platform_peers=PLATFORM_NET)
    assert s.agent_platform_host_check is on
    validate_startup(s)


@pytest.mark.parametrize("value", ["on", "true", "none", "hostname"])
@pytest.mark.parametrize("mode", ["platform", "tokens"])
def test_an_unknown_host_check_value_refuses_to_start(monkeypatch, value: str, mode: str) -> None:
    monkeypatch.setenv("HANGAR_AGENT_PLATFORM_HOST_CHECK", value)
    s = _settings(agent_auth_select=mode, agent_platform_peers=PLATFORM_NET)
    assert s.agent_platform_host_check is True  # until then, the narrower reading
    with pytest.raises(StartupError) as exc:
        validate_startup(s)
    assert "HANGAR_AGENT_PLATFORM_HOST_CHECK must be 'self'" in str(exc.value)


@pytest.mark.parametrize(
    ("interfaces", "reason"),
    [
        (None, "could not be read"),
        (netif.LocalInterfaces(addresses=frozenset(), networks=()), "no non-loopback address"),
    ],
)
def test_a_host_check_without_own_addresses_refuses_to_start(
    monkeypatch, interfaces: netif.LocalInterfaces | None, reason: str
) -> None:
    fake_interfaces(monkeypatch, interfaces)
    with pytest.raises(StartupError) as exc:
        validate_startup(_settings(agent_auth_select="platform", agent_platform_peers=PLATFORM_NET))
    assert "HANGAR_AGENT_PLATFORM_HOST_CHECK=self" in str(exc.value)
    assert reason in str(exc.value)
    # Off, or in tokens mode, nothing needs them.
    monkeypatch.setenv("HANGAR_AGENT_PLATFORM_HOST_CHECK", "off")
    validate_startup(_settings(agent_auth_select="platform", agent_platform_peers=PLATFORM_NET))
    monkeypatch.delenv("HANGAR_AGENT_PLATFORM_HOST_CHECK")
    validate_startup(_settings(agent_auth_select="tokens", agent_platform_peers=PLATFORM_NET))


def test_the_settings_are_read_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("HANGAR_AGENT_PLATFORM_PEERS", PLATFORM_NET)
    monkeypatch.setenv("HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED", "true")
    s = Settings()
    assert s.agent_platform_peer_networks == [ipaddress.ip_network(PLATFORM_NET)]
    assert s.agent_platform_allow_forwarded is True
    monkeypatch.setenv("HANGAR_AGENT_PLATFORM_PEERS", "")  # Compose's unset
    assert Settings().agent_platform_peers is None
    monkeypatch.setenv("HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED", "perhaps")
    with pytest.raises(ValidationError):
        Settings()


def test_address_matching_is_by_network_and_fails_closed() -> None:
    nets = parse_address_list("10.20.0.0/24, fd00::/64, not-an-address")
    assert [str(n) for n in nets] == ["10.20.0.0/24", "fd00::/64"]
    assert address_in("10.20.0.200", nets)
    assert address_in("fd00::5", nets)
    assert address_in("::ffff:10.20.0.9", nets)
    for outside in ("10.20.1.1", "fd01::5", "testclient", "", None, "10.20.0.1%eth0x"):
        assert not address_in(outside, nets), outside
    # An IPv4-mapped entry matches the IPv4 peer it names, either way it is reported.
    mapped = parse_address_list("::ffff:10.20.0.0/120")
    assert address_in("10.20.0.5", mapped) and address_in("::ffff:10.20.0.5", mapped)
