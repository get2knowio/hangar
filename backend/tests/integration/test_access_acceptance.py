"""Hermetic mirror of the packaged acceptance suite (spec 003 FR-025, deploy/acceptance/run.sh).

Runs the same scenarios under TestClient: in each protected mode the intended identity
succeeds, a second identity is denied, a forged header / anonymous request is denied,
protected changes require an authorized identity and are attributed to it in the audit log,
and no configured secret appears in any GET response, the posture export or the logs.
"""

from __future__ import annotations

import base64
import json
import logging
import time
from collections.abc import Iterator

import itsdangerous
import pytest
import structlog
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from hangar.config import Settings, set_settings

PROXY_SECRET = "acceptance-proxy-secret-0123456789abcdef"
SESSION_SECRET = "acceptance-session-secret-0123456789abcdef"
CLIENT_SECRET = "acceptance-oidc-client-secret-value"
WEBHOOK_SECRET = "acceptance-webhook-secret-value"
TOKEN = "ghp_acceptanceTokenValue0123456789abcdefXYZ"
KEY = Fernet.generate_key().decode()

PROTECTED_CHANGES = [
    ("post", "/api/v1/repos/gh-main/hangar/checks/license/remediate", {"kind": "config_pr"}),
    (
        "post",
        "/api/v1/providers",
        {"provider_type": "github", "label": "gh:x", "scope": "s", "credential": TOKEN},
    ),
    ("put", "/api/v1/providers/gh-main/repos", {"repos": None}),
    ("put", "/api/v1/providers/gh-main/credential", {"credential": TOKEN}),
    ("delete", "/api/v1/providers/gitea", None),
    ("post", "/api/v1/providers/sync", None),
]


def _send(client: TestClient, method: str, path: str, body, headers=None):
    kwargs = {"headers": headers or {}}
    if body is not None:
        kwargs["json"] = body
    return getattr(client, method)(path, **kwargs)


# --- forward-auth ----------------------------------------------------------------------


@pytest.fixture
def fa(monkeypatch) -> Iterator[TestClient]:
    monkeypatch.setenv("HANGAR_ACCESS_MODE", "forward-auth")
    monkeypatch.setenv("HANGAR_FORWARD_AUTH_ALLOWED_USER", "alice")
    monkeypatch.setenv("HANGAR_TRUSTED_PROXY_SECRET", PROXY_SECRET)
    monkeypatch.setenv("HANGAR_SECRET_KEY", KEY)
    monkeypatch.setenv("HANGAR_WEBHOOK_SECRET", WEBHOOK_SECRET)
    set_settings(Settings())
    from hangar.main import create_app

    with TestClient(create_app()) as c:
        yield c


def _proxy(user: str) -> dict[str, str]:
    return {"X-Hangar-Proxy-Secret": PROXY_SECRET, "Remote-User": user}


def test_forward_auth_intended_identity_succeeds(fa: TestClient) -> None:
    r = fa.get("/api/v1/me", headers=_proxy("alice"))
    assert r.status_code == 200
    assert r.json()["actor"] == "alice"


def test_forward_auth_second_identity_denied(fa: TestClient) -> None:
    assert fa.get("/api/v1/me", headers=_proxy("bob")).status_code == 403
    assert fa.get("/api/v1/fleet/overview", headers=_proxy("bob")).status_code == 403


def test_forward_auth_forged_header_without_proxy_proof_denied(fa: TestClient) -> None:
    r = fa.get("/api/v1/me", headers={"Remote-User": "alice"})
    assert r.status_code == 403
    wrong = {"X-Hangar-Proxy-Secret": "x" * 40, "Remote-User": "alice"}
    assert fa.get("/api/v1/me", headers=wrong).status_code == 403


@pytest.mark.parametrize(("method", "path", "body"), PROTECTED_CHANGES)
def test_forward_auth_protected_changes_need_authorized_identity(
    fa: TestClient, method: str, path: str, body
) -> None:
    before = len(fa.get("/api/v1/providers/audit?limit=500", headers=_proxy("alice")).json())
    conns_before = fa.get("/api/v1/providers", headers=_proxy("alice")).json()["connections"]
    for headers in ({}, {"Remote-User": "alice"}, _proxy("bob")):
        r = _send(fa, method, path, body, headers)
        assert r.status_code in (401, 403), (method, path, headers, r.status_code)
    after = len(fa.get("/api/v1/providers/audit?limit=500", headers=_proxy("alice")).json())
    conns_after = fa.get("/api/v1/providers", headers=_proxy("alice")).json()["connections"]
    assert after == before, "a refused request wrote an audit entry"
    assert conns_after == conns_before, "a refused request changed a connection"


def test_forward_auth_audit_actor_is_the_proxy_identity(fa: TestClient) -> None:
    r = fa.post(
        "/api/v1/repos/gh-main/hangar/checks/license/remediate",
        json={"kind": "config_pr"},
        headers=_proxy("alice"),
    )
    assert r.status_code == 200, r.text
    assert r.json()["audit"]["actor"] == "alice"
    entries = fa.get("/api/v1/providers/audit?limit=5", headers=_proxy("alice")).json()
    assert entries[0]["actor"] == "alice"


# --- oidc --------------------------------------------------------------------------------


@pytest.fixture
def oidc(monkeypatch) -> Iterator[TestClient]:
    monkeypatch.setenv("HANGAR_ACCESS_MODE", "oidc")
    monkeypatch.setenv("HANGAR_OIDC_ISSUER", "https://idp.example.com")
    monkeypatch.setenv("HANGAR_OIDC_CLIENT_ID", "hangar")
    monkeypatch.setenv("HANGAR_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setenv("HANGAR_OIDC_ALLOWED_USERS", "alice@example.com")
    monkeypatch.setenv("HANGAR_SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setenv("HANGAR_SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("HANGAR_OIDC_REDIRECT_URL", "http://testserver/auth/callback")
    monkeypatch.setenv("HANGAR_SECRET_KEY", KEY)
    set_settings(Settings())
    from hangar.main import create_app

    with TestClient(create_app()) as c:
        yield c


def _cookie(payload: dict, secret: str = SESSION_SECRET) -> dict[str, str]:
    signer = itsdangerous.TimestampSigner(secret)
    value = signer.sign(base64.b64encode(json.dumps(payload).encode())).decode()
    return {"Cookie": f"hangar_session={value}"}


def _alice(**extra: object) -> dict[str, str]:
    payload: dict[str, object] = {"actor": "alice@example.com", "exp": int(time.time()) + 600}
    payload.update(extra)
    return _cookie(payload)


def test_oidc_intended_identity_succeeds(oidc: TestClient) -> None:
    r = oidc.get("/api/v1/me", headers=_alice())
    assert r.status_code == 200
    assert r.json()["actor"] == "alice@example.com"


def test_oidc_second_identity_session_denied(oidc: TestClient) -> None:
    """A validly signed session for an identity outside the allowlist is refused — the
    allowlist is re-checked on every request, not only at login."""
    bob = _cookie({"actor": "bob@example.com", "exp": int(time.time()) + 600})
    assert oidc.get("/api/v1/me", headers=bob).status_code == 401


def test_oidc_session_without_expiry_denied(oidc: TestClient) -> None:
    assert (
        oidc.get("/api/v1/me", headers=_cookie({"actor": "alice@example.com"})).status_code == 401
    )


def test_oidc_expired_session_denied(oidc: TestClient) -> None:
    assert oidc.get("/api/v1/me", headers=_alice(exp=int(time.time()) - 1)).status_code == 401


def test_oidc_session_signed_with_rotated_secret_denied(oidc: TestClient) -> None:
    """Rotating HANGAR_SESSION_SECRET revokes every session."""
    old = _cookie({"actor": "alice@example.com", "exp": int(time.time()) + 600}, "o" * 40)
    assert oidc.get("/api/v1/me", headers=old).status_code == 401


def test_oidc_allowlist_change_revokes_existing_session(oidc: TestClient) -> None:
    from hangar.config import get_settings

    headers = _alice()
    assert oidc.get("/api/v1/me", headers=headers).status_code == 200
    get_settings().oidc_allowed_users = "carol@example.com"
    assert oidc.get("/api/v1/me", headers=headers).status_code == 401


def test_oidc_group_session_is_rechecked(monkeypatch, oidc: TestClient) -> None:
    from hangar.config import get_settings

    get_settings().oidc_allowed_users = None
    get_settings().oidc_allowed_groups = "ops"
    assert oidc.get("/api/v1/me", headers=_alice(groups=["ops"])).status_code == 200
    assert oidc.get("/api/v1/me", headers=_alice(groups=["dev"])).status_code == 401


@pytest.mark.parametrize(("method", "path", "body"), PROTECTED_CHANGES)
def test_oidc_protected_changes_need_authorized_session(
    oidc: TestClient, method: str, path: str, body
) -> None:
    bob = _cookie({"actor": "bob@example.com", "exp": int(time.time()) + 600})
    for headers in ({}, bob, _cookie({"actor": "alice@example.com"})):
        r = _send(oidc, method, path, body, headers)
        assert r.status_code == 401, (method, path, r.status_code)


def test_oidc_audit_actor_is_the_session_identity(oidc: TestClient) -> None:
    r = oidc.post(
        "/api/v1/repos/gh-main/hangar/checks/license/remediate",
        json={"kind": "config_pr"},
        headers=_alice(),
    )
    assert r.status_code == 200, r.text
    assert r.json()["audit"]["actor"] == "alice@example.com"


def test_oidc_logout_clears_the_session(oidc: TestClient) -> None:
    r = oidc.post("/auth/logout", headers=_alice())
    assert r.status_code == 200
    assert "hangar_session=null" in r.headers.get("set-cookie", "") or "Max-Age=0" in r.headers.get(
        "set-cookie", ""
    )


# --- missing trust fails closed (startup) --------------------------------------------------


def test_forward_auth_without_trust_refuses_to_start(monkeypatch) -> None:
    from hangar.config import StartupError

    monkeypatch.setenv("HANGAR_ACCESS_MODE", "forward-auth")
    monkeypatch.setenv("HANGAR_FORWARD_AUTH_ALLOWED_USER", "alice")
    set_settings(Settings())
    from hangar.main import create_app

    with pytest.raises(StartupError, match="proxy trust"), TestClient(create_app()):
        pass


# --- no secret in responses, posture export or logs ----------------------------------------


def _all_get_bodies(client: TestClient, headers: dict[str, str]) -> list[str]:
    paths = [
        "/health",
        "/api/v1/health",
        "/api/v1/me",
        "/api/v1/access",
        "/auth/info",
        "/api/v1/fleet/overview",
        "/api/v1/fleet/scorecard",
        "/api/v1/catalog",
        "/api/v1/policy",
        "/api/v1/providers",
        "/api/v1/providers/audit",
        "/api/v1/repos/gh-main/hangar",
    ]
    bodies = []
    for path in paths:
        r = client.get(path, headers=headers)
        assert r.status_code == 200, (path, r.status_code)
        bodies.append(r.text)
    return bodies


def test_no_secret_in_responses_posture_or_logs(fa: TestClient) -> None:
    captured = structlog.testing.LogCapture()
    from hangar.logging_redaction import redact_processor

    structlog.configure(processors=[redact_processor, captured])
    try:
        # Store a live credential + webhook secret, then exercise every read path.
        r = fa.post(
            "/api/v1/providers",
            json={
                "provider_type": "github",
                "label": "gh:live",
                "scope": "org · 0 repos",
                "credential": TOKEN,
                "webhook_secret": "per-connection-hook-secret",
            },
            headers=_proxy("alice"),
        )
        assert r.status_code == 201, r.text
        structlog.get_logger("acceptance").warning("probe", error=f"boom {TOKEN} {PROXY_SECRET}")
        bodies = _all_get_bodies(fa, _proxy("alice")) + [r.text]
    finally:
        from hangar.main import _configure_logging

        _configure_logging()
    logs = json.dumps(captured.entries)
    for secret in (PROXY_SECRET, KEY, WEBHOOK_SECRET, TOKEN, "per-connection-hook-secret"):
        for body in bodies:
            assert secret not in body
        assert secret not in logs
    assert "[redacted]" in logs
    logging.getLogger(__name__).debug("scan complete")
