"""Agent tokens pass through the spec-003 access boundary, never around it (spec 008 US1).

Constitution III (non-negotiable): the agent channel is opt-in, every agent request needs a
valid token, forward-auth keeps its trusted-peer requirement, tokens die with revocation,
expiry, a change of access mode or the issuer's removal from the allowlist, and a token is
honoured nowhere but /api/v1/agent/.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from hangar.auth.agent_tokens import RateLimiter
from hangar.config import Settings, set_settings
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AgentTokenRow
from tests.integration.agent_support import agent_app, bearer, issue, run

WHOAMI = "/api/v1/agent/whoami"


async def _row(token_id: str) -> AgentTokenRow | None:
    async with get_sessionmaker()() as s:
        return await s.get(AgentTokenRow, token_id)


async def _set(token_id: str, **fields) -> None:
    async with get_sessionmaker()() as s:
        row = await s.get(AgentTokenRow, token_id)
        assert row is not None
        for k, v in fields.items():
            setattr(row, k, v)
        await s.commit()


# ------------------------------------------------------------------ opt-in
def test_agent_channel_is_disabled_by_default(client) -> None:
    r = client.get(WHOAMI, headers=bearer("hgr_at_000000000000_" + "a" * 43))
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "agent_access_disabled"
    # The agent is pointed at the operator's switch (Providers → Agent access), not a restart.
    assert "Providers → Agent access" in r.json()["detail"]["action"]
    r = client.post(
        "/api/v1/access/agent-tokens", json={"name": "x", "connection_ids": ["gh-main"]}
    )
    assert r.status_code == 409
    assert "Turn agent access on" in r.json()["detail"]
    listing = client.get("/api/v1/access/agent-tokens").json()
    assert listing["agent_access_enabled"] is False


# ------------------------------------------------------------- issue + storage
def test_issue_returns_plaintext_once_and_stores_only_a_digest(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        token, info = issue(c, ["gh-main"])
        assert token.startswith("hgr_at_") and info["id"] in token
        row = run(_row(info["id"]))
        assert row is not None
        assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
        assert token not in repr(row.__dict__)
        listing = c.get("/api/v1/access/agent-tokens")
        assert listing.status_code == 200
        assert token not in listing.text and row.token_hash not in listing.text
        assert listing.json()["tokens"][0]["active"] is True
        assert info["scopes"] == ["findings:read"]
        assert info["issued_access_mode"] == "disabled"


def test_issue_validates_connections_repos_scopes_and_expiry(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        url = "/api/v1/access/agent-tokens"
        assert c.post(url, json={"name": "x", "connection_ids": []}).status_code == 422
        # Review regression: a whitespace-only name used to be stored as an empty name.
        assert c.post(url, json={"name": "   ", "connection_ids": ["gh-main"]}).status_code == 422
        assert c.post(url, json={"name": "x", "connection_ids": ["nope"]}).status_code == 422
        # fix:pr exists since spec 012 but is refused while HANGAR_AGENT_FIX_PR is off.
        assert (
            c.post(
                url, json={"name": "x", "connection_ids": ["gh-main"], "scopes": ["fix:pr"]}
            ).status_code
            == 409
        )
        assert (
            c.post(
                url, json={"name": "x", "connection_ids": ["gh-main"], "scopes": ["admin"]}
            ).status_code
            == 422
        )
        assert (
            c.post(
                url, json={"name": "x", "connection_ids": ["gh-main"], "expires_in_days": 91}
            ).status_code
            == 422
        )
        assert (
            c.post(
                url, json={"name": "x", "connection_ids": ["gh-main"], "expires_in_days": 0}
            ).status_code
            == 422
        )
        # A repo on a connection outside the token's list is refused.
        r = c.post(
            url,
            json={
                "name": "x",
                "connection_ids": ["gh-main"],
                "repos": [{"connection_id": "gh-labs", "repo_id": "webhook-lab"}],
            },
        )
        assert r.status_code == 422
        r = c.post(
            url,
            json={
                "name": "x",
                "connection_ids": ["gh-main"],
                "repos": [{"connection_id": "gh-main", "repo_id": "missing"}],
            },
        )
        assert r.status_code == 422


def test_valid_token_admits_and_reports_scope(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        token, info = issue(c, ["gh-main"], scopes=["findings:read", "verify"])
        r = c.get(WHOAMI, headers=bearer(token))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["token_id"] == info["id"]
        assert body["scopes"] == ["findings:read", "verify"]
        assert [x["connection_id"] for x in body["connections"]] == ["gh-main"]
        assert set(body["tools"]) == {
            "hangar_resolve_repo",
            "hangar_list_findings",
            "hangar_get_fix_plan",
            "hangar_verify_fix",
        }


def test_read_only_token_hides_and_refuses_verify(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        token, _ = issue(c, ["gh-main"])
        assert "hangar_verify_fix" not in c.get(WHOAMI, headers=bearer(token)).json()["tools"]
        r = c.post(
            "/api/v1/agent/repos/gh-main/hola/verifications",
            json={"check_ids": ["two_fa"]},
            headers=bearer(token),
        )
        assert r.status_code == 403
        assert r.json()["detail"]["code"] == "missing_scope"


# ---------------------------------------------------- rejection (one generic 401)
def test_missing_malformed_unknown_and_wrong_secret_tokens_are_401(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        token, _ = issue(c, ["gh-main"])
        wrong_secret = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
        for headers in (
            {},
            bearer("nonsense"),
            bearer("hgr_at_ffffffffffff_" + "a" * 43),
            bearer(wrong_secret),
            {"Authorization": f"Basic {token}"},
        ):
            r = c.get(WHOAMI, headers=headers)
            assert r.status_code == 401, headers
            assert r.json()["detail"]["code"] == "invalid_token"


def test_revocation_takes_effect_on_the_next_request(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        token, info = issue(c, ["gh-main"])
        assert c.get(WHOAMI, headers=bearer(token)).status_code == 200
        r = c.delete(f"/api/v1/access/agent-tokens/{info['id']}")
        assert r.status_code == 200 and r.json()["info"]["active"] is False
        assert c.get(WHOAMI, headers=bearer(token)).status_code == 401
        # Idempotent, and an unknown id is 404.
        assert c.delete(f"/api/v1/access/agent-tokens/{info['id']}").status_code == 200
        assert c.delete("/api/v1/access/agent-tokens/at_000000000000").status_code == 404


def test_expired_token_is_refused(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        token, info = issue(c, ["gh-main"])
        run(_set(info["id"], expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        assert c.get(WHOAMI, headers=bearer(token)).status_code == 401
        listing = c.get("/api/v1/access/agent-tokens").json()["tokens"]
        assert listing[0]["active"] is False


def test_token_issued_in_disabled_mode_dies_when_protection_is_enabled(monkeypatch) -> None:
    """A token minted while Hangar ran unauthenticated must not survive turning auth on."""
    with agent_app(monkeypatch) as c:
        token, _ = issue(c, ["gh-main"])
    monkeypatch.setenv("HANGAR_ACCESS_MODE", "forward-auth")
    monkeypatch.setenv("HANGAR_FORWARD_AUTH_ALLOWED_USER", "paul")
    monkeypatch.setenv("HANGAR_TRUSTED_PROXY_SECRET", "s" * 40)
    set_settings(Settings())
    from hangar.main import create_app

    with TestClient(create_app()) as c2:
        r = c2.get(WHOAMI, headers={**bearer(token), "X-Hangar-Proxy-Secret": "s" * 40})
        assert r.status_code == 401


# ----------------------------------------------------------------- forward-auth
def _fa_env() -> dict[str, str]:
    return {
        "HANGAR_ACCESS_MODE": "forward-auth",
        "HANGAR_FORWARD_AUTH_ALLOWED_USER": "paul",
        "HANGAR_TRUSTED_PROXY_SECRET": "p" * 40,
    }


_PROXY = {"X-Hangar-Proxy-Secret": "p" * 40}


def test_forward_auth_agent_requests_still_require_the_trusted_proxy(monkeypatch) -> None:
    with agent_app(monkeypatch, **_fa_env()) as c:
        token, info = issue(c, ["gh-main"], headers={**_PROXY, "Remote-User": "paul"})
        assert info["issued_by"] == "paul"
        # Through the proxy: admitted with the token alone.
        assert c.get(WHOAMI, headers={**bearer(token), **_PROXY}).status_code == 200
        # A valid token from an untrusted peer is refused exactly like a UI request would be.
        r = c.get(WHOAMI, headers=bearer(token))
        assert r.status_code == 403 and r.json()["detail"]["code"] == "untrusted_peer"
        # A proxy identity that is not the operator is refused even with a valid token.
        r = c.get(WHOAMI, headers={**bearer(token), **_PROXY, "Remote-User": "mallory"})
        assert r.status_code == 403 and r.json()["detail"]["code"] == "identity_mismatch"
        # The operator's identity without a token is not enough on the agent prefix.
        r = c.get(WHOAMI, headers={**_PROXY, "Remote-User": "paul"})
        assert r.status_code == 401
        # Issuing requires the operator: an agent token is not accepted on /access/.
        r = c.post(
            "/api/v1/access/agent-tokens",
            headers={**bearer(token), **_PROXY},
            json={"name": "x", "connection_ids": ["gh-main"]},
        )
        assert r.status_code == 401


def test_forward_auth_token_dies_when_issuer_leaves_the_allowlist(monkeypatch) -> None:
    with agent_app(monkeypatch, **_fa_env()) as c:
        token, _ = issue(c, ["gh-main"], headers={**_PROXY, "Remote-User": "paul"})
    monkeypatch.setenv("HANGAR_FORWARD_AUTH_ALLOWED_USER", "someone-else")
    with agent_app(monkeypatch) as c2:
        assert c2.get(WHOAMI, headers={**bearer(token), **_PROXY}).status_code == 401


def test_token_is_not_accepted_outside_the_agent_prefix(monkeypatch) -> None:
    with agent_app(monkeypatch, **_fa_env()) as c:
        token, _ = issue(c, ["gh-main"], headers={**_PROXY, "Remote-User": "paul"})
        for path in (
            "/api/v1/me",
            "/api/v1/fleet/overview",
            "/api/v1/providers",
            "/api/v1/repos/gh-main/hola",
        ):
            r = c.get(path, headers={**bearer(token), **_PROXY})
            assert r.status_code == 401, path


# ------------------------------------------------------------------------ oidc
def _oidc_env() -> dict[str, str]:
    return {
        "HANGAR_ACCESS_MODE": "oidc",
        "HANGAR_OIDC_ISSUER": "https://idp.example.com",
        "HANGAR_OIDC_CLIENT_ID": "hangar",
        "HANGAR_OIDC_CLIENT_SECRET": "shh",
        "HANGAR_SESSION_SECRET": "test-session-signing-secret-at-least-32-chars",
        "HANGAR_OIDC_ALLOWED_GROUPS": "ops",
        "HANGAR_SESSION_COOKIE_SECURE": "false",
    }


def _oidc_cookie(payload: dict) -> dict[str, str]:
    import base64
    import json

    import itsdangerous

    signer = itsdangerous.TimestampSigner("test-session-signing-secret-at-least-32-chars")
    data = base64.b64encode(json.dumps(payload).encode())
    return {"Cookie": f"hangar_session={signer.sign(data).decode()}"}


def test_oidc_token_bound_to_issuer_groups_and_session_ignored(monkeypatch) -> None:
    import time

    session = {
        "actor": "alice@example.com",
        "sub": "u-1",
        "groups": ["ops"],
        "exp": time.time() + 3600,
    }
    with agent_app(monkeypatch, **_oidc_env()) as c:
        token, info = issue(c, ["gh-main"], headers=_oidc_cookie(session))
        assert info["issued_by"] == "alice@example.com"
        assert c.get(WHOAMI, headers=bearer(token)).status_code == 200
        # The browser session alone does not open the agent prefix.
        assert c.get(WHOAMI, headers=_oidc_cookie(session)).status_code == 401
        row = run(_row(info["id"]))
        assert row is not None and row.issuer_groups == ["ops"] and row.issuer_sub == "u-1"
    # The group is removed from the allowlist: the issuer is no longer admitted.
    monkeypatch.setenv("HANGAR_OIDC_ALLOWED_GROUPS", "admins")
    with agent_app(monkeypatch, **{**_oidc_env(), "HANGAR_OIDC_ALLOWED_GROUPS": "admins"}) as c2:
        assert c2.get(WHOAMI, headers=bearer(token)).status_code == 401


# ------------------------------------------------------------- scope + limits
def test_repo_outside_the_token_scope_is_not_found(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        token, _ = issue(c, ["gh-main"], repos=[{"connection_id": "gh-main", "repo_id": "hola"}])
        ok = c.get("/api/v1/agent/repos/gh-main/hola/findings", headers=bearer(token))
        assert ok.status_code == 200
        for path in (
            "/api/v1/agent/repos/gh-main/hangar/findings",
            "/api/v1/agent/repos/gh-labs/webhook-lab/findings",
            "/api/v1/agent/repos/gh-main/does-not-exist/findings",
        ):
            r = c.get(path, headers=bearer(token))
            assert r.status_code == 404 and r.json()["detail"]["code"] == "repo_not_found"


def test_per_token_rate_limit(monkeypatch) -> None:
    from hangar.auth import agent_tokens

    monkeypatch.setattr(agent_tokens, "limiter", RateLimiter(limit=3, window=60))
    from hangar.auth import forward_auth

    monkeypatch.setattr(forward_auth, "limiter", agent_tokens.limiter)
    with agent_app(monkeypatch) as c:
        token, _ = issue(c, ["gh-main"])
        codes = [c.get(WHOAMI, headers=bearer(token)).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]
        r = c.get(WHOAMI, headers=bearer(token))
        assert r.json()["detail"]["code"] == "rate_limited"
        assert int(r.headers["Retry-After"]) >= 1


def test_posture_warns_when_agent_access_is_enabled(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        codes = [w["code"] for w in c.get("/api/v1/access").json()["warnings"]]
        assert "agent-access" in codes


def test_forward_auth_refuses_an_untrusted_agent_peer_before_any_database_read(
    monkeypatch,
) -> None:
    """The proxy checks read only the request, so an untrusted peer costs no database read.

    Same refusals as before (shape and code); they are simply decided first — including when
    the channel itself is off, which used to be looked up before the peer was checked.
    """
    from hangar.services import agent_access

    with agent_app(monkeypatch, **_fa_env()) as c:
        token, _ = issue(c, ["gh-main"], headers={**_PROXY, "Remote-User": "paul"})
        assert (
            c.put(
                "/api/v1/access/agent-access",
                json={"enabled": False},
                headers={**_PROXY, "Remote-User": "paul"},
            ).json()["enabled"]
            is False
        )
        real = agent_access.resolve
        calls: list[str] = []

        async def counting(*args, **kwargs):
            calls.append("resolve")
            return await real(*args, **kwargs)

        monkeypatch.setattr(agent_access, "resolve", counting)
        r = c.get(WHOAMI, headers=bearer(token))
        assert r.status_code == 403
        assert r.json()["detail"] == {
            "code": "untrusted_peer",
            "message": "This request did not come through Hangar's trusted proxy.",
            "action": "Use the proxy URL the operator uses for Hangar, not Hangar's own address.",
        }
        r = c.get(WHOAMI, headers={**bearer(token), **_PROXY, "Remote-User": "mallory"})
        assert r.status_code == 403 and r.json()["detail"]["code"] == "identity_mismatch"
        assert calls == []
        # Through the proxy the channel state IS read (and here refuses: it was switched off).
        r = c.get(WHOAMI, headers={**bearer(token), **_PROXY})
        assert r.status_code == 403 and r.json()["detail"]["code"] == "agent_access_disabled"
        assert calls == ["resolve"]
