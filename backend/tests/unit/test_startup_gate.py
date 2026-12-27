"""Startup gate table (spec 003, contracts/startup-gate.md G1–G26).

Each row is a configuration and the expected outcome: refuse (with the variable the message
must name) or start (optionally with a warning code). Settings are built with explicit
kwargs; the conftest environment is the canonical ``HANGAR_ACCESS_MODE=disabled``, so every
row that tests another mode overrides ``access_mode_select`` explicitly.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from hangar.__main__ import server_options
from hangar.auth.posture import warnings_for
from hangar.config import Settings, StartupError, set_settings, validate_startup

FERNET = Fernet.generate_key().decode()
PROXY_SECRET = "p" * 32
SESSION_SECRET = "s" * 40


def _fa(**kw: object) -> Settings:
    base: dict[str, object] = dict(
        access_mode_select="forward-auth",
        forward_auth=None,
        forward_auth_allowed_user="alice",
        trusted_proxy_secret=PROXY_SECRET,
        host="127.0.0.1",
        secret_key=FERNET,
    )
    base.update(kw)
    return Settings(**base)


def _oidc(**kw: object) -> Settings:
    base: dict[str, object] = dict(
        access_mode_select="oidc",
        forward_auth=None,
        oidc_issuer="https://idp.example.com",
        oidc_client_id="hangar",
        oidc_client_secret="client-secret",
        oidc_allowed_users="alice@example.com",
        oidc_redirect_url="https://hangar.example.com/auth/callback",
        session_secret=SESSION_SECRET,
        host="127.0.0.1",
        secret_key=FERNET,
    )
    base.update(kw)
    return Settings(**base)


def _dis(**kw: object) -> Settings:
    base: dict[str, object] = dict(
        access_mode_select="disabled", forward_auth=None, host="127.0.0.1", secret_key=FERNET
    )
    base.update(kw)
    return Settings(**base)


REFUSE = [
    ("G1 no selector", lambda: _dis(access_mode_select=None), "HANGAR_ACCESS_MODE"),
    (
        "G1 empty selectors",
        lambda: _dis(access_mode_select="", forward_auth=""),
        "HANGAR_ACCESS_MODE",
    ),
    (
        "G3 unknown legacy",
        lambda: _dis(access_mode_select=None, forward_auth="yes"),
        "unrecognized",
    ),
    ("G4 ambiguous", lambda: _dis(forward_auth="enabled"), "Ambiguous"),
    (
        "G8 disabled on private LAN bind",
        lambda: _dis(host="192.168.1.10"),
        "HANGAR_ALLOW_PUBLIC_BIND",
    ),
    ("G8 disabled on 0.0.0.0", lambda: _dis(host="0.0.0.0"), "HANGAR_ALLOW_PUBLIC_BIND"),
    ("G8 forward-auth on public", lambda: _fa(host="8.8.8.8"), "HANGAR_ALLOW_PUBLIC_BIND"),
    (
        "G10 no allowed user",
        lambda: _fa(forward_auth_allowed_user=None),
        "HANGAR_FORWARD_AUTH_ALLOWED_USER",
    ),
    (
        "G10 blank allowed user",
        lambda: _fa(forward_auth_allowed_user="  "),
        "HANGAR_FORWARD_AUTH_ALLOWED_USER",
    ),
    ("G11 no trust", lambda: _fa(trusted_proxy_secret=None), "HANGAR_TRUSTED_PROXY_CIDR"),
    ("G12 all-v4 cidr", lambda: _fa(trusted_proxy_cidr="0.0.0.0/0"), "every address"),
    ("G12 all-v6 cidr", lambda: _fa(trusted_proxy_cidr="::/0"), "every address"),
    ("G13 short secret", lambda: _fa(trusted_proxy_secret="short"), "at least 32"),
    ("G15 no issuer", lambda: _oidc(oidc_issuer=None), "HANGAR_OIDC_ISSUER"),
    ("G15 no client secret", lambda: _oidc(oidc_client_secret=None), "HANGAR_OIDC_CLIENT_SECRET"),
    ("G16 no allowlist", lambda: _oidc(oidc_allowed_users=None), "HANGAR_OIDC_ALLOWED_USERS"),
    ("G17 no session secret", lambda: _oidc(session_secret=None), "HANGAR_SESSION_SECRET"),
    ("G17 short session secret", lambda: _oidc(session_secret="x" * 31), "HANGAR_SESSION_SECRET"),
    (
        "G17 session secret == key",
        lambda: _oidc(secret_key="k" * 40, session_secret="k" * 40),
        "must differ",
    ),
    ("G18 missing CA bundle", lambda: _oidc(oidc_ca_bundle="/nonexistent/ca.pem"), "missing file"),
    (
        "G19 http redirect with secure cookie",
        lambda: _oidc(oidc_redirect_url="http://hangar.lan/auth/callback"),
        "HANGAR_OIDC_REDIRECT_URL",
    ),
    ("G20 unusable key", lambda: _dis(secret_key="too-short"), "HANGAR_SECRET_KEY"),
    (
        "G22 previous without current",
        lambda: _dis(secret_key=None, secret_key_previous="old" * 12),
        "HANGAR_SECRET_KEY_PREVIOUS",
    ),
    ("G24 postgres without password", lambda: _dis(postgres_host="db"), "HANGAR_POSTGRES_PASSWORD"),
    (
        "G25 short service token",
        lambda: _dis(agent_service_token="t" * 31),
        "HANGAR_AGENT_SERVICE_TOKEN must be at least 32",
    ),
    (
        "G25 service token with a space",
        lambda: _dis(agent_service_token="t" * 20 + " " + "t" * 20),
        "printable ASCII",
    ),
    (
        "G25 service token with non-ASCII",
        lambda: _dis(agent_service_token="t" * 32 + "é"),
        "printable ASCII",
    ),
    (
        "G25 service token == encryption key",
        lambda: _dis(agent_service_token=FERNET),
        "must differ from HANGAR_SECRET_KEY",
    ),
    (
        "G25 service token == proxy secret",
        lambda: _fa(agent_service_token=PROXY_SECRET),
        "must differ from HANGAR_TRUSTED_PROXY_SECRET",
    ),
    (
        "G25 service token == session secret",
        lambda: _oidc(agent_service_token=SESSION_SECRET),
        "must differ from HANGAR_SESSION_SECRET",
    ),
    (
        "G25 service token == webhook secret",
        lambda: _dis(agent_service_token="w" * 40, webhook_secret="w" * 40),
        "must differ from HANGAR_WEBHOOK_SECRET",
    ),
    # Review of PR #308: an issued agent token pasted as the service token would outlive its
    # own revocation (the service token is tried first) and gain every connection.
    (
        "G25 service token is an issued agent token",
        lambda: _dis(
            agent_service_token="hgr_at_0123456789ab_" + "Zq3_-x9LmP2rT8vW" * 2 + "k" * 11
        ),
        "must not be an issued agent token.*openssl rand -hex 32",
    ),
    (
        "G25 service token with the issued-token prefix",
        lambda: _dis(agent_service_token="hgr_" + "Zq3x9LmP2rT8vWa1" * 2),
        "start with 'hgr_'",
    ),
    # Low entropy: long enough, but guessable whatever its length.
    (
        "G25 service token of one repeated character",
        lambda: _dis(agent_service_token="a" * 40),
        "at least 10 different characters.*openssl rand -hex 32",
    ),
    (
        "G25 service token of a repeated short pattern",
        lambda: _dis(agent_service_token="password" * 5),
        "at least 10 different characters",
    ),
    # A typo in HANGAR_FORWARDED_ALLOW_IPS would make uvicorn match nothing, silently.
    (
        "G26 forwarded allow-list is not an address",
        lambda: _dis(forwarded_allow_ips="traefik"),
        "HANGAR_FORWARDED_ALLOW_IPS must be.*'traefik'",
    ),
    (
        "G26 forwarded allow-list network with host bits",
        lambda: _dis(forwarded_allow_ips="127.0.0.1, 172.30.5.1/24"),
        "HANGAR_FORWARDED_ALLOW_IPS must be.*'172.30.5.1/24'",
    ),
    (
        "G26 forwarded allow-list mixes * with addresses",
        lambda: _dis(forwarded_allow_ips="10.0.0.1,*"),
        r"\* \(only valid on its own\)",
    ),
    ("G26 forwarded allow-list empty", lambda: _dis(forwarded_allow_ips="  "), "is empty"),
]


@pytest.mark.parametrize(("label", "build", "names"), REFUSE, ids=[r[0] for r in REFUSE])
def test_refuses(label: str, build, names: str) -> None:
    with pytest.raises(StartupError, match=names):
        validate_startup(build())


def test_a_service_token_refusal_never_echoes_the_value() -> None:
    value = "short-but-recognisable-zz"
    with pytest.raises(StartupError) as exc:
        validate_startup(_dis(agent_service_token=value))
    assert value not in str(exc.value)


def test_a_strong_distinct_service_token_starts_and_empty_means_unset() -> None:
    validate_startup(_dis(agent_service_token="A1b2-C3d4_" * 4))
    assert _dis(agent_service_token="").agent_service_token is None
    validate_startup(_dis(agent_service_token=""))


def test_generated_service_tokens_clear_the_distinct_character_floor() -> None:
    # The floor must never refuse what the docs tell operators to generate.
    import secrets

    for _ in range(200):
        validate_startup(_dis(agent_service_token=secrets.token_hex(32)))
        validate_startup(_dis(agent_service_token=secrets.token_urlsafe(32)))


def test_the_issued_token_shape_in_config_matches_agent_tokens() -> None:
    # config.py repeats the issued-token shape (agent_tokens imports config); keep them equal.
    from hangar import config
    from hangar.auth import agent_tokens

    assert config._ISSUED_TOKEN_PREFIX == agent_tokens.TOKEN_PREFIX
    assert config._ISSUED_TOKEN_RE.pattern == agent_tokens._TOKEN_RE.pattern
    _, plaintext, _ = agent_tokens.new_token()
    with pytest.raises(StartupError, match="must not be an issued agent token"):
        validate_startup(_dis(agent_service_token=plaintext))


def test_service_token_verify_is_off_by_default_and_strict(monkeypatch) -> None:
    from pydantic import ValidationError

    assert _dis().agent_service_token_verify is False
    monkeypatch.setenv("HANGAR_AGENT_SERVICE_TOKEN_VERIFY", "true")
    assert Settings().agent_service_token_verify is True
    monkeypatch.setenv("HANGAR_AGENT_SERVICE_TOKEN_VERIFY", "perhaps")
    with pytest.raises(ValidationError):
        Settings()


def test_refusal_lists_every_problem_at_once() -> None:
    """One restart cycle per problem is a poor experience: all are named together."""
    with pytest.raises(StartupError) as exc:
        validate_startup(_fa(forward_auth_allowed_user=None, trusted_proxy_secret=None))
    assert "HANGAR_FORWARD_AUTH_ALLOWED_USER" in str(exc.value)
    assert "HANGAR_TRUSTED_PROXY_CIDR" in str(exc.value)


def _codes(settings: Settings) -> set[str]:
    validate_startup(settings)  # must not raise
    return {w["code"] for w in warnings_for(settings)}


START = [
    ("G5 agreeing selectors", lambda: _dis(forward_auth="disabled"), "legacy-selector"),
    (
        "G6 legacy only",
        lambda: _dis(access_mode_select=None, forward_auth="disabled"),
        "legacy-selector",
    ),
    (
        "G6 legacy forward-auth alias",
        lambda: _fa(access_mode_select=None, forward_auth="forward-auth"),
        "legacy-selector",
    ),
    ("G7 disabled loopback", lambda: _dis(), "evaluation-mode"),
    ("G7 disabled localhost", lambda: _dis(host="localhost"), "evaluation-mode"),
    (
        "G9 disabled acknowledged",
        lambda: _dis(host="0.0.0.0", allow_public_bind=True),
        "public-bind",
    ),
    (
        "G9 forward-auth container",
        lambda: _fa(host="0.0.0.0", allow_public_bind=True),
        "public-bind",
    ),
    (
        "G14 broad cidr no secret",
        lambda: _fa(trusted_proxy_secret=None, trusted_proxy_cidr="172.16.0.0/12"),
        "broad-proxy-cidr",
    ),
    ("G21 derived key", lambda: _dis(secret_key="h" * 64), "derived-key"),
    ("G23 ignored in disabled", lambda: _dis(forward_auth_allowed_user="alice"), "ignored-setting"),
    (
        "G23 ignored in forward-auth",
        lambda: _fa(oidc_allowed_users="bob@example.com"),
        "ignored-setting",
    ),
    ("G23 ignored in oidc", lambda: _oidc(trusted_proxy_secret=PROXY_SECRET), "ignored-setting"),
    ("oidc TLS disabled", lambda: _oidc(oidc_verify_ssl=False), "oidc-tls-disabled"),
    ("no key", lambda: _dis(secret_key=None), "no-encryption-key"),
]


@pytest.mark.parametrize(("label", "build", "code"), START, ids=[r[0] for r in START])
def test_starts_with_warning(label: str, build, code: str) -> None:
    assert code in _codes(build())


def test_narrow_cidr_without_secret_starts_quietly() -> None:
    codes = _codes(_fa(trusted_proxy_secret=None, trusted_proxy_cidr="10.0.5.0/24"))
    assert "broad-proxy-cidr" not in codes


def test_broad_cidr_with_secret_does_not_warn() -> None:
    assert "broad-proxy-cidr" not in _codes(_fa(trusted_proxy_cidr="172.16.0.0/12"))


def test_complete_protected_configs_start() -> None:
    assert isinstance(validate_startup(_fa()), list)
    assert isinstance(validate_startup(_oidc()), list)
    assert isinstance(
        validate_startup(_oidc(oidc_allowed_users=None, oidc_allowed_groups="ops")), list
    )


def test_insecure_cookie_allows_http_redirect_for_local_dev() -> None:
    settings = _oidc(
        oidc_redirect_url="http://localhost/auth/callback", session_cookie_secure=False
    )
    assert "insecure-cookie" in _codes(settings)


def test_existing_ca_bundle_accepted(tmp_path: Path) -> None:
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n-----END CERTIFICATE-----\n")
    validate_startup(_oidc(oidc_ca_bundle=str(ca)))


def test_session_secret_never_falls_back_to_encryption_key() -> None:
    assert _oidc(session_secret=None).effective_session_secret is None


def test_unset_message_names_canonical_selector_and_its_values() -> None:
    """The old message named only the legacy HANGAR_FORWARD_AUTH (spec 002 finding)."""
    with pytest.raises(StartupError) as exc:
        validate_startup(_dis(access_mode_select=None))
    text = str(exc.value)
    for token in ("HANGAR_ACCESS_MODE", "forward-auth", "oidc", "disabled"):
        assert token in text


def test_launcher_binds_the_gated_host_and_port() -> None:
    """FR-005: the socket the launcher opens is the one the gate validated.

    uvicorn's proxy-header rewriting stays off: it would replace the direct peer the
    forward-auth trust check reads before the app could record it. The app applies
    HANGAR_FORWARDED_ALLOW_IPS itself (hangar.auth.client_address).
    """
    set_settings(
        _dis(host="0.0.0.0", port=8123, allow_public_bind=True, forwarded_allow_ips="10.9.0.0/16")
    )
    try:
        assert server_options() == {"host": "0.0.0.0", "port": 8123, "proxy_headers": False}
    finally:
        set_settings(Settings())


@pytest.mark.parametrize("value", ["127.0.0.1", "*", " 172.30.5.0/24 , 10.0.0.7 ", "::1,fd00::/8"])
def test_well_formed_forwarded_allow_lists_start(value: str) -> None:
    validate_startup(_dis(forwarded_allow_ips=value))


def test_forwarded_allow_list_defaults_to_loopback() -> None:
    assert _dis().forwarded_allow_ips == "127.0.0.1"
