"""Platform mode answers the agent paths only to the platform's own network (spec 008 FR-004d).

Owner decision: with ``HANGAR_AGENT_AUTH=platform`` the app-specific endpoint should not answer
anyone but the platform. So (Constitution III — fail closed, no oracle):

- a request to ``/mcp`` or ``/api/v1/agent/`` whose DIRECT peer is not in
  ``HANGAR_AGENT_PLATFORM_PEERS`` gets exactly what a path Hangar does not have gets (same
  status, body and headers), even with the valid service token, before any token check,
  agent-access read or failure-throttle accounting, and is logged at debug at most;
- ``X-Forwarded-For`` never makes a peer the platform;
- a platform peer's request carrying proxy-forwarding headers gets the same 404 unless
  ``HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED=true`` — and even then not from a peer that is also in
  ``HANGAR_FORWARDED_ALLOW_IPS`` or ``HANGAR_TRUSTED_PROXY_CIDR`` (a proxy relaying outside
  traffic);
- startup refuses platform mode without the setting, and a malformed value in any mode (G28);
- tokens mode is unchanged.
"""

from __future__ import annotations

import ipaddress
from typing import Any

import pytest
import structlog
from pydantic import ValidationError

from hangar.auth.agent_tokens import SERVICE_TOKEN_ID, auth_failure_limiter
from hangar.auth.client_address import address_in, parse_address_list
from hangar.config import Settings, StartupError, validate_startup
from tests.integration.agent_support import agent_app, bearer, issue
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
# A path no route serves, for each method the agent paths take.
NOWHERE = "/api/v1/no-such-route"
FORWARDING = {
    "X-Forwarded-For": "198.51.100.4",
    "X-Forwarded-Host": "hangar.example.com",
    "Forwarded": "for=198.51.100.4",
    "X-Real-IP": "198.51.100.4",
}


def _shape(r: Any) -> tuple[int, bytes, list[tuple[str, str]]]:
    return r.status_code, r.content, sorted(r.headers.multi_items())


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


# ------------------------------------------------------------- outsiders get a plain 404
@pytest.mark.parametrize("credential", ["service token", "none", "garbage"])
def test_an_outsider_gets_exactly_an_unknown_routes_answer(monkeypatch, credential: str) -> None:
    headers = {
        "service token": SVC,
        "none": {},
        "garbage": bearer("not-a-token"),
    }[credential]
    with agent_app(monkeypatch, peer=OUTSIDER, **PLATFORM) as c:
        unknown_get, unknown_post = _unknown(c, "GET"), _unknown(c, "POST")
        assert unknown_get[0] == 404 and unknown_get[1] == b'{"detail":"Not Found"}'
        for name, r in _agent_requests(c, headers).items():
            expected = unknown_get if name.startswith("GET") else unknown_post
            assert _shape(r) == expected, name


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
    with agent_app(monkeypatch, peer=OUTSIDER, **PLATFORM) as c:
        s = c.get("/api/v1/access/agent-access")
        assert s.status_code == 200
        assert s.json()["platform_peers_configured"] is True
        assert "10.20" not in s.text  # the addresses are never shown


def test_behind_forward_auth_an_outsider_never_reaches_the_proxy_check(monkeypatch) -> None:
    fa = {
        "HANGAR_ACCESS_MODE": "forward-auth",
        "HANGAR_FORWARD_AUTH_ALLOWED_USER": "paul",
        "HANGAR_TRUSTED_PROXY_SECRET": "p" * 40,
    }
    proxy = {"X-Hangar-Proxy-Secret": "p" * 40}
    with agent_app(monkeypatch, peer=OUTSIDER, **PLATFORM, **fa) as c:
        # Not the forward-auth 403 untrusted_peer — that would say the path exists. Even the
        # proxy secret does not make an outsider the platform.
        for headers in ({**SVC}, {**SVC, **proxy}):
            r = c.get(WHOAMI, headers=headers)
            assert (r.status_code, r.json()) == (404, {"detail": "Not Found"})
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM, **fa) as c:
        # The platform still passes the proxy trust, as before.
        r = c.get(WHOAMI, headers=SVC)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "untrusted_peer"
        assert c.get(WHOAMI, headers={**SVC, **proxy}).status_code == 200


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


def test_an_outsider_is_logged_at_debug_at_most(monkeypatch) -> None:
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
        # Nothing above debug anywhere mentions the outsider …
        assert [e for e in logs if OUTSIDER in str(e)] == []
    # … and the refusal itself is recorded at debug, with the peer, once per request.
    assert {level for level, _, _ in recorder.calls} == {"debug"}
    assert len(recorder.calls) == 5
    assert all(kw["peer"] == OUTSIDER for _, _, kw in recorder.calls)


# ------------------------------------------------------ proxy-forwarding headers
@pytest.mark.parametrize("header", sorted(FORWARDING))
def test_a_relayed_request_from_the_platform_network_gets_404(monkeypatch, header: str) -> None:
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        headers = {**SVC, header: FORWARDING[header]}
        for name, r in _agent_requests(c, headers).items():
            expected = _unknown(c, "GET" if name.startswith("GET") else "POST")
            assert _shape(r) == expected, (header, name)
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
     "10.20.0.7,", " , "],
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
    ],
)
def test_accepted_peer_lists(value: str, networks: list[str]) -> None:
    s = _settings(agent_auth_select="platform", agent_platform_peers=value)
    validate_startup(s)
    assert [str(n) for n in s.agent_platform_peer_networks] == networks


def test_tokens_mode_needs_no_peers() -> None:
    validate_startup(_settings(agent_auth_select="tokens"))
    validate_startup(_settings(agent_auth_select=None, agent_service_token=None))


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
