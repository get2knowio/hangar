"""T067 — fail-closed startup gate (FR-029/FR-030)."""

from __future__ import annotations

import pytest

from hangar.config import AccessMode, Settings, StartupError, validate_startup


def test_unset_forward_auth_raises() -> None:
    settings = Settings(access_mode_select=None, forward_auth=None, host="127.0.0.1")
    assert settings.access_mode is None
    with pytest.raises(StartupError):
        validate_startup(settings)


def test_disabled_mode_returns_warning() -> None:
    settings = Settings(access_mode_select="disabled", host="127.0.0.1")
    assert settings.access_mode is AccessMode.disabled
    warnings = validate_startup(settings)
    assert any("disabled" in w.lower() for w in warnings)


def test_public_bind_without_allow_raises() -> None:
    # A genuinely public address must trip the bind gate.
    settings = Settings(access_mode_select="disabled", host="8.8.8.8", allow_public_bind=False)
    assert settings.binds_public is True
    with pytest.raises(StartupError):
        validate_startup(settings)


def test_public_bind_with_allow_does_not_raise() -> None:
    settings = Settings(access_mode_select="disabled", host="8.8.8.8", allow_public_bind=True)
    # should not raise; returns warnings list
    warnings = validate_startup(settings)
    assert isinstance(warnings, list)


def test_unspecified_host_is_public_when_an_interface_is(monkeypatch: pytest.MonkeyPatch) -> None:
    """0.0.0.0 / :: listen on every interface, so the bind is public exactly when one of
    them is (Constitution III) -- and when they cannot be read, the gate fails closed."""
    import ipaddress

    import hangar.config as config

    public = {ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("8.8.8.8")}
    for found in (public, None):
        monkeypatch.setattr(config, "wildcard_bind_addresses", lambda _ip, f=found: f)
        for host in ("0.0.0.0", "::"):
            settings = Settings(access_mode_select="disabled", host=host, allow_public_bind=False)
            assert settings.binds_public is True, (host, found)
            with pytest.raises(StartupError):
                validate_startup(settings)
    # ...and is allowed once the operator explicitly opts in.
    ok = Settings(access_mode_select="disabled", host="0.0.0.0", allow_public_bind=True)
    assert isinstance(validate_startup(ok), list)


def test_forward_auth_without_trust_refuses() -> None:
    """Spec 003: forward-auth with no proxy trust used to start and reject every request
    (looking like an outage); it is now an incomplete configuration and refuses to start."""
    settings = Settings(
        access_mode_select="forward-auth", forward_auth_allowed_user="alice", host="127.0.0.1"
    )
    with pytest.raises(StartupError, match="HANGAR_TRUSTED_PROXY_SECRET"):
        validate_startup(settings)


# --- OIDC mode (access-mode amendment) ---


def test_oidc_mode_missing_config_raises() -> None:
    # access_mode_select wins over the conftest legacy default; issuer/client are missing.
    settings = Settings(
        access_mode_select="oidc",
        oidc_issuer=None,
        oidc_client_id=None,
        oidc_client_secret=None,
        host="127.0.0.1",
    )
    assert settings.access_mode is AccessMode.oidc
    with pytest.raises(StartupError, match="HANGAR_OIDC_ISSUER"):
        validate_startup(settings)


def test_oidc_mode_fully_configured_warns_not_raises() -> None:
    settings = Settings(
        access_mode_select="oidc",
        oidc_issuer="https://idp.example.com",
        oidc_client_id="hangar",
        oidc_client_secret="shh",
        session_secret="s" * 32,
        oidc_allowed_users="alice@example.com",
        oidc_redirect_url="https://hangar.example.com/auth/callback",
        host="127.0.0.1",
    )
    assert settings.access_mode is AccessMode.oidc
    assert isinstance(validate_startup(settings), list)  # no raise


def test_access_mode_select_disagreeing_with_legacy_is_refused() -> None:
    # HANGAR_ACCESS_MODE is canonical, but a contradicting legacy value is ambiguous (spec 003).
    settings = Settings(access_mode_select="disabled", forward_auth="enabled", host="127.0.0.1")
    assert settings.access_mode is AccessMode.disabled
    with pytest.raises(StartupError, match="Ambiguous"):
        validate_startup(settings)


def test_legacy_forward_auth_still_resolves_when_access_mode_unset() -> None:
    settings = Settings(access_mode_select=None, forward_auth="enabled", host="127.0.0.1")
    assert settings.access_mode is AccessMode.forward_auth


def test_invalid_access_mode_value_rejected() -> None:
    with pytest.raises(ValueError, match="HANGAR_ACCESS_MODE"):
        Settings(access_mode_select="nope")
