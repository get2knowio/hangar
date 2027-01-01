"""``HANGAR_AGENT_AUTH=platform``: an authenticating platform in front of Hangar owns agent access.

Owner decision: behind such a platform Hangar must not run a second, competing identity system.
So in platform mode (Constitution III, non-negotiable — no weaker door, no oracle):

- Hangar issues no agent token (409 ``agent_tokens_platform_managed``); listing and revoking keep
  working, so tokens issued earlier stay visible (suspended, ``platform_managed``) and can be
  cleaned up;
- only the service token authenticates on ``/mcp`` and ``/api/v1/agent/``; any issued token, valid
  or not, is refused exactly like an unknown token (same status, same body, no lookup);
- startup refuses platform mode without ``HANGAR_AGENT_SERVICE_TOKEN``, and any value of
  ``HANGAR_AGENT_AUTH`` other than ``tokens`` / ``platform`` (G27), naming variables only.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from hangar.auth.agent_tokens import PLATFORM_INVALID_TOKEN_ACTION, SERVICE_TOKEN_ID
from hangar.config import AgentAuthMode, Settings, StartupError, validate_startup
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AgentTokenRow
from tests.integration.agent_support import (
    SELF_INTERFACES,
    agent_app,
    bearer,
    fake_interfaces,
    issue,
    run,
)
from tests.integration.test_mcp_http import ALL_TOOLS, rpc, tools_list

SERVICE_TOKEN = "svc-Tk_" + "7f3Q9xLm2Ra8" * 3
ENV = {"HANGAR_AGENT_SERVICE_TOKEN": SERVICE_TOKEN}
# The platform's own network, and the address its requests arrive from (FR-004d).
PLATFORM_NET = "10.20.0.0/24"
PLATFORM_PEER = "10.20.0.7"
PLATFORM = {**ENV, "HANGAR_AGENT_AUTH": "platform", "HANGAR_AGENT_PLATFORM_PEERS": PLATFORM_NET}
WHOAMI = "/api/v1/agent/whoami"
SWITCH = "/api/v1/access/agent-access"
TOKENS = "/api/v1/access/agent-tokens"
FINDINGS = "/api/v1/agent/repos/gh-main/get2know-web/findings"
UNKNOWN = "hgr_at_000000000000_" + "A" * 43  # well-formed, never issued


async def _row(token_id: str) -> AgentTokenRow:
    async with get_sessionmaker()() as s:
        row = (
            await s.execute(select(AgentTokenRow).where(AgentTokenRow.id == token_id))
        ).scalar_one()
        return row


@pytest.fixture(autouse=True)
def _own_interfaces(monkeypatch) -> None:
    # The startup gate reads the container's interfaces in platform mode (Host check): never
    # the test host's /proc.
    fake_interfaces(monkeypatch, SELF_INTERFACES)


def _issue_in_tokens_mode(monkeypatch: Any) -> tuple[str, dict]:
    """A valid issued token, from an install that ran in tokens mode before."""
    with agent_app(monkeypatch, **ENV) as c:
        token, info = issue(c, ["gh-main"], scopes=["findings:read", "verify"])
        assert c.get(WHOAMI, headers=bearer(token)).status_code == 200
    return token, info


def _refusal(c: Any, headers: dict[str, str]) -> list[tuple[int, Any, str | None]]:
    out = []
    for r in (c.get(WHOAMI, headers=headers), c.get(FINDINGS, headers=headers)):
        out.append((r.status_code, r.json(), r.headers.get("www-authenticate")))
    r = rpc(c, "tools/list", headers=headers)
    out.append((r.status_code, r.json(), r.headers.get("www-authenticate")))
    return out


# ----------------------------------------------- only the service token authenticates
def test_an_issued_token_is_refused_exactly_like_an_unknown_one(monkeypatch) -> None:
    token, info = _issue_in_tokens_mode(monkeypatch)
    last_used = run(_row(info["id"])).last_used_at
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        issued = _refusal(c, bearer(token))
        unknown = _refusal(c, bearer(UNKNOWN))
        garbage = _refusal(c, bearer("not-a-token"))
        missing = _refusal(c, {})
        assert issued == unknown == garbage == missing
        status, body, _ = issued[0]
        assert status == 401
        assert body["detail"]["code"] == "invalid_token"
        assert body["detail"]["action"] == PLATFORM_INVALID_TOKEN_ACTION
        # Not even looked up: its last-used time is untouched.
        assert run(_row(info["id"])).last_used_at == last_used
        # …while the platform's service token works on both paths.
        me = c.get(WHOAMI, headers=bearer(SERVICE_TOKEN)).json()
        assert me["token_id"] == SERVICE_TOKEN_ID
        assert tools_list(c, SERVICE_TOKEN) == ALL_TOOLS[:3]


def test_back_in_tokens_mode_the_unrevoked_token_works_again(monkeypatch) -> None:
    token, _ = _issue_in_tokens_mode(monkeypatch)
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        assert c.get(WHOAMI, headers=bearer(token)).status_code == 401
    monkeypatch.setenv("HANGAR_AGENT_AUTH", "tokens")
    with agent_app(monkeypatch, **ENV) as c:
        assert c.get(WHOAMI, headers=bearer(token)).status_code == 200


def test_failed_issued_tokens_count_against_the_failure_budget(monkeypatch) -> None:
    from hangar.auth import agent_tokens

    monkeypatch.setattr(agent_tokens.auth_failure_limiter, "limit", 3)
    token, _ = _issue_in_tokens_mode(monkeypatch)
    agent_tokens.auth_failure_limiter.reset()
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        for _ in range(3):
            assert c.get(WHOAMI, headers=bearer(token)).status_code == 401
        r = c.get(WHOAMI, headers=bearer(SERVICE_TOKEN))
        assert r.status_code == 429 and r.json()["detail"]["code"] == "rate_limited"
    agent_tokens.auth_failure_limiter.reset()


# ------------------------------------------------- no issuance; list and revoke stay
def test_issuing_is_refused_with_a_platform_managed_code(monkeypatch) -> None:
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        r = c.post(TOKENS, json={"name": "x", "connection_ids": ["gh-main"]})
        assert r.status_code == 409
        detail = r.json()["detail"]
        assert detail["code"] == "agent_tokens_platform_managed"
        assert "HANGAR_AGENT_AUTH=platform" in detail["message"]
        # Refused before anything else, even with agent access switched off.
        assert c.put(SWITCH, json={"enabled": False}).status_code == 200
        r = c.post(TOKENS, json={"name": "x", "connection_ids": ["gh-main"]})
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "agent_tokens_platform_managed"

        async def count() -> int:
            async with get_sessionmaker()() as s:
                return len((await s.execute(select(AgentTokenRow.id))).scalars().all())

        assert run(count()) == 0


def test_earlier_tokens_are_listed_as_suspended_and_can_be_revoked(monkeypatch) -> None:
    token, info = _issue_in_tokens_mode(monkeypatch)
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        listing = c.get(TOKENS).json()
        assert listing["agent_auth"] == "platform"
        (t,) = listing["tokens"]
        assert t["id"] == info["id"]
        assert (t["active"], t["suspended"], t["suspended_reason"]) == (
            False,
            True,
            "platform_managed",
        )
        # Platform wins over the switch as the reason: it outlasts a switch.
        assert c.put(SWITCH, json={"enabled": False}).status_code == 200
        (t,) = c.get(TOKENS).json()["tokens"]
        assert t["suspended_reason"] == "platform_managed"
        r = c.delete(f"{TOKENS}/{info['id']}")
        assert r.status_code == 200, r.text
        revoked = r.json()["info"]
        assert revoked["revoked_at"] is not None
        assert (revoked["suspended"], revoked["suspended_reason"]) == (False, None)
        assert c.put(SWITCH, json={"enabled": True}).status_code == 200
    # Revoked for good: tokens mode does not bring it back.
    monkeypatch.setenv("HANGAR_AGENT_AUTH", "tokens")
    with agent_app(monkeypatch, **ENV) as c:
        assert c.get(WHOAMI, headers=bearer(token)).status_code == 401


def test_tokens_mode_reports_the_switch_as_the_suspension_reason(monkeypatch) -> None:
    with agent_app(monkeypatch, **ENV) as c:
        issue(c, ["gh-main"])
        (t,) = c.get(TOKENS).json()["tokens"]
        assert (t["active"], t["suspended"], t["suspended_reason"]) == (True, False, None)
        c.put(SWITCH, json={"enabled": False})
        (t,) = c.get(TOKENS).json()["tokens"]
        assert (t["suspended"], t["suspended_reason"]) == (True, "agent_access_off")
        assert c.get(TOKENS).json()["agent_auth"] == "tokens"


# ------------------------------------------------------------ posture and setting
def test_the_setting_and_posture_report_platform_mode(monkeypatch) -> None:
    with agent_app(monkeypatch, peer=PLATFORM_PEER, **PLATFORM) as c:
        s = c.get(SWITCH).json()
        assert s["agent_auth"] == "platform" and s["service_token_configured"] is True
        warnings = {w["code"]: w["message"] for w in c.get("/api/v1/access").json()["warnings"]}
        assert "agent-auth-platform" in warnings
        assert "issues no agent tokens" in warnings["agent-auth-platform"]
        assert "accept only the service token" in warnings["agent-access"]
        assert SERVICE_TOKEN not in str(warnings)
        # Shown while the channel is off too: it says who owns agent access on this install.
        c.put(SWITCH, json={"enabled": False})
        codes = {w["code"] for w in c.get("/api/v1/access").json()["warnings"]}
        assert "agent-auth-platform" in codes and "agent-access" not in codes
    monkeypatch.delenv("HANGAR_AGENT_AUTH")
    with agent_app(monkeypatch, **ENV) as c:
        codes = {w["code"] for w in c.get("/api/v1/access").json()["warnings"]}
        assert "agent-auth-platform" not in codes
        assert c.get(SWITCH).json()["agent_auth"] == "tokens"


# ------------------------------------------------------------------ startup gate (G27)
def _settings(**kw: Any) -> Settings:
    from cryptography.fernet import Fernet

    base: dict[str, Any] = dict(
        access_mode_select="disabled",
        forward_auth=None,
        host="127.0.0.1",
        secret_key=Fernet.generate_key().decode(),
    )
    base.update(kw)
    return Settings(**base)


def test_platform_mode_without_the_service_token_refuses_to_start() -> None:
    with pytest.raises(StartupError) as exc:
        validate_startup(_settings(agent_auth_select="platform", agent_platform_peers=PLATFORM_NET))
    msg = str(exc.value)
    assert "HANGAR_AGENT_AUTH=platform requires HANGAR_AGENT_SERVICE_TOKEN" in msg


@pytest.mark.parametrize("value", ["platfrom", "token", "both", "true", "1"])
def test_an_unknown_agent_auth_value_refuses_to_start(value: str) -> None:
    with pytest.raises(StartupError) as exc:
        validate_startup(_settings(agent_auth_select=value, agent_service_token=SERVICE_TOKEN))
    msg = str(exc.value)
    assert "HANGAR_AGENT_AUTH must be 'tokens'" in msg
    assert SERVICE_TOKEN not in msg
    # Until then, an unreadable value is read as the narrower mode.
    assert _settings(agent_auth_select=value).agent_auth is AgentAuthMode.platform


@pytest.mark.parametrize(
    ("value", "mode"),
    [
        (None, AgentAuthMode.tokens),
        ("", AgentAuthMode.tokens),
        ("  ", AgentAuthMode.tokens),
        ("tokens", AgentAuthMode.tokens),
        ("Platform", AgentAuthMode.platform),
        (" platform ", AgentAuthMode.platform),
    ],
)
def test_accepted_agent_auth_values(value: str | None, mode: AgentAuthMode) -> None:
    s = _settings(
        agent_auth_select=value,
        agent_service_token=SERVICE_TOKEN,
        agent_platform_peers=PLATFORM_NET,
    )
    assert s.agent_auth is mode
    validate_startup(s)


def test_the_variable_is_read_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("HANGAR_AGENT_AUTH", "platform")
    assert Settings().agent_auth is AgentAuthMode.platform
