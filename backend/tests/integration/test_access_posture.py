"""Access posture: visible before connecting, and secret-free (spec 003 FR-012/FR-013)."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from hangar.auth.posture import build_posture, ignored_settings
from hangar.config import Settings, set_settings


@pytest.fixture(autouse=True)
def _restore():
    yield
    set_settings(Settings())


def test_posture_endpoint_in_evaluation_mode(client: TestClient) -> None:
    body = client.get("/api/v1/access").json()
    assert body["mode"] == "disabled"
    assert body["evaluation"] is True
    assert body["selector"] == "HANGAR_ACCESS_MODE"
    assert body["encryption"]["status"] == "fernet"
    assert body["encryption"]["can_store"] is True
    assert body["credentials"]["demo"] == 3
    assert any(w["code"] == "evaluation-mode" for w in body["warnings"])


def test_restrictions_ignored_by_the_active_mode_are_listed(monkeypatch) -> None:
    monkeypatch.setenv("HANGAR_FORWARD_AUTH_ALLOWED_USER", "alice")
    monkeypatch.setenv("HANGAR_OIDC_ALLOWED_GROUPS", "ops")
    set_settings(Settings())
    from hangar.main import create_app

    with TestClient(create_app()) as c:
        body = c.get("/api/v1/access").json()
    assert set(body["ignored"]) >= {
        "HANGAR_FORWARD_AUTH_ALLOWED_USER",
        "HANGAR_OIDC_ALLOWED_GROUPS",
    }
    ignored_warnings = [w for w in body["warnings"] if w["code"] == "ignored-setting"]
    assert len(ignored_warnings) == 2


def test_forward_auth_ignores_oidc_settings() -> None:
    s = Settings(
        access_mode_select="forward-auth",
        forward_auth_allowed_user="alice",
        trusted_proxy_secret="p" * 32,
        oidc_allowed_users="bob@x",
        session_secret="s" * 32,
    )
    assert ignored_settings(s) == ["HANGAR_OIDC_ALLOWED_USERS", "HANGAR_SESSION_SECRET"]


def test_oidc_ignores_forward_auth_settings() -> None:
    s = Settings(
        access_mode_select="oidc",
        forward_auth_allowed_user="alice",
        trusted_proxy_cidr="10.0.0.0/24",
    )
    assert ignored_settings(s) == ["HANGAR_FORWARD_AUTH_ALLOWED_USER", "HANGAR_TRUSTED_PROXY_CIDR"]


def test_posture_reports_who_may_enter_without_secrets() -> None:
    secrets = {
        "secret_key": Fernet.generate_key().decode(),
        "secret_key_previous": "previous-secret-key-value-0123456789",
        "session_secret": "session-secret-value-0123456789abcdef",
        "trusted_proxy_secret": "proxy-secret-value-0123456789abcdef",
        "oidc_client_secret": "client-secret-value-0123456789",
        "webhook_secret": "webhook-secret-value-0123456789",
        "postgres_password": "postgres-password-value",
    }
    s = Settings(
        access_mode_select="oidc",
        oidc_issuer="https://idp",
        oidc_client_id="hangar",
        oidc_allowed_users="alice@example.com",
        oidc_allowed_groups="ops",
        **secrets,
    )
    posture = build_posture(s, {"ok": 1, "missing": 0, "unreadable": 0, "demo": 0})
    assert posture["identity"]["allowed_users"] == ["alice@example.com"]
    assert posture["identity"]["allowed_groups"] == ["ops"]
    assert posture["oidc"]["tls"] == "system"
    assert posture["encryption"]["previous_configured"] is True
    text = str(posture)
    for value in secrets.values():
        assert value not in text


def test_no_key_is_visible_before_connecting(monkeypatch) -> None:
    monkeypatch.delenv("HANGAR_SECRET_KEY", raising=False)
    set_settings(Settings())
    from hangar.main import create_app

    with TestClient(create_app()) as c:
        body = c.get("/api/v1/access").json()
    assert body["encryption"] == {
        "status": "missing",
        "previous_configured": False,
        "can_store": False,
    }
    assert any(w["code"] == "no-encryption-key" for w in body["warnings"])


def test_posture_is_behind_the_access_gate(monkeypatch) -> None:
    monkeypatch.setenv("HANGAR_ACCESS_MODE", "forward-auth")
    monkeypatch.setenv("HANGAR_FORWARD_AUTH_ALLOWED_USER", "alice")
    monkeypatch.setenv("HANGAR_TRUSTED_PROXY_SECRET", "p" * 32)
    set_settings(Settings())
    from hangar.main import create_app

    with TestClient(create_app()) as c:
        assert c.get("/api/v1/access").status_code == 403
