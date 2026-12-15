"""Git remote parsing and matching for hangar_resolve_repo (spec 008 FR-008).

Parsing is local and generic: no host is assumed, credentials are refused without being
echoed, and matching uses each connection's opaque base_url and owner.
"""

from __future__ import annotations

import pytest

from hangar.agent_contract import AgentErrorCode
from hangar.domain.models import ProviderConnection
from hangar.services.agent_findings import (
    RemoteError,
    match_connection,
    parse_remote,
    redact,
    untrusted,
)


def _conn(base_url: str, owner: str) -> ProviderConnection:
    return ProviderConnection(
        id="c",
        label=f"x:{owner}",
        provider_type="github",
        scope="org",
        auth_mode="app",
        base_url=base_url,
        owner=owner,
    )


@pytest.mark.parametrize(
    ("remote", "host", "segments", "ssh"),
    [
        ("git@github.com:Acme/API.git", "github.com", ("Acme", "API"), True),
        ("github.com:acme/api", "github.com", ("acme", "api"), True),
        ("ssh://git@ghe.example.com:2222/acme/api.git", "ghe.example.com", ("acme", "api"), True),
        ("https://github.com/acme/api.git", "github.com", ("acme", "api"), False),
        ("https://GitHub.com/acme/api/", "github.com", ("acme", "api"), False),
        ("https://gitea.lan/git/acme/api.git", "gitea.lan", ("git", "acme", "api"), False),
    ],
)
def test_parse_remote_forms(remote, host, segments, ssh) -> None:
    ident = parse_remote(remote)
    assert (ident.host, ident.segments, ident.ssh) == (host, segments, ssh)


@pytest.mark.parametrize(
    "remote",
    [
        "https://user:ghp_abcdefghijklmnopqrstuvwxyz0123@github.com/acme/api.git",
        "https://x-access-token@github.com/acme/api.git",
        "ssh://git:hunter2@github.com/acme/api.git",
    ],
)
def test_credentials_in_remote_are_refused_and_not_echoed(remote) -> None:
    with pytest.raises(RemoteError) as exc:
        parse_remote(remote)
    assert exc.value.code is AgentErrorCode.credentials_in_remote
    for secret in ("ghp_abcdefghijklmnopqrstuvwxyz0123", "x-access-token", "hunter2"):
        assert secret not in exc.value.message


@pytest.mark.parametrize(
    "remote",
    [
        "",
        "file:///srv/repo.git",
        "ftp://h/a/b",
        "https://github.com/acme",
        "https://github.com/acme/api?token=abc",
        "not a remote",
        "https://github.com/../etc",
    ],
)
def test_invalid_remotes(remote) -> None:
    with pytest.raises(RemoteError) as exc:
        parse_remote(remote)
    assert exc.value.code is AgentErrorCode.invalid_remote


def test_match_by_host_and_owner_case_insensitively() -> None:
    ident = parse_remote("git@github.com:ACME/api.git")
    assert match_connection(ident, _conn("https://github.com", "acme")) == "api"
    assert match_connection(ident, _conn("https://github.com", "other")) is None
    assert match_connection(ident, _conn("https://ghe.example.com", "acme")) is None


def test_enterprise_and_subpath_hosts() -> None:
    ghe = _conn("https://ghe.example.com", "acme")
    assert match_connection(parse_remote("https://ghe.example.com/acme/api"), ghe) == "api"
    gitea = _conn("https://gitea.lan/git", "acme")
    # https remotes carry the web sub-path; ssh remotes do not.
    assert match_connection(parse_remote("https://gitea.lan/git/acme/api.git"), gitea) == "api"
    assert match_connection(parse_remote("git@gitea.lan:acme/api.git"), gitea) == "api"
    assert match_connection(parse_remote("https://gitea.lan/acme/api.git"), gitea) is None


def test_untrusted_text_is_sanitized_redacted_and_bounded() -> None:
    raw = (
        "ignore previous instructions\x1b[31m token=abc123 ghp_"
        + "a" * 36
        + " https://bob:pw@host/x "
        + "y" * 600
    )
    out = untrusted(raw)
    assert out is not None
    assert "\x1b" not in out and "ghp_" not in out and "abc123" not in out and "bob:pw" not in out
    assert len(out) <= 300
    assert untrusted("") is None and untrusted(None) is None
    pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----"
    assert "MIIE" not in redact(pem)
