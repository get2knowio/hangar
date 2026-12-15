"""Regression test for #206: the adopter Compose example must forward every
access-restricting setting, so a restriction configured in deploy/.env is never
silently dropped on its way into the container."""

from __future__ import annotations

import re
from pathlib import Path

from hangar.config import Settings

_DEPLOY = Path(__file__).resolve().parents[3] / "deploy"

# Settings whose only effect is to narrow who may enter or which peer is trusted.
_RESTRICTIONS = (
    "HANGAR_FORWARD_AUTH_ALLOWED_USER",
    "HANGAR_TRUSTED_PROXY_SECRET",
    "HANGAR_OIDC_ALLOWED_USERS",
    "HANGAR_OIDC_ALLOWED_GROUPS",
    "HANGAR_OIDC_GROUPS_CLAIM",
)


def _forwarded() -> dict[str, str]:
    text = (_DEPLOY / "docker-compose.example.yml").read_text()
    pattern = re.compile(r"^\s+(HANGAR_[A-Z_]+):\s*\$\{(HANGAR_[A-Z_]+):-([^}]*)\}\s*$", re.M)
    out: dict[str, str] = {}
    for key, source, default in pattern.findall(text):
        assert key == source, f"{key} is fed from a differently named variable {source}"
        out[key] = default
    return out


def test_every_access_restriction_is_forwarded() -> None:
    forwarded = _forwarded()
    missing = [name for name in _RESTRICTIONS if name not in forwarded]
    assert not missing, f"example compose drops access restrictions: {missing}"


def test_every_forwarded_restriction_is_documented() -> None:
    documented = (_DEPLOY / ".env.example").read_text()
    for name in _RESTRICTIONS:
        assert name in documented, f"{name} forwarded but not documented in deploy/.env.example"


def test_forwarded_defaults_match_application_defaults() -> None:
    """An unset value must behave exactly like the app's own default — an empty
    string is "not set" for the optional restrictions, and the groups claim keeps
    the application default rather than becoming empty."""
    forwarded = _forwarded()
    defaults = Settings.model_fields
    for name in _RESTRICTIONS:
        field = defaults[name.removeprefix("HANGAR_").lower()]
        expected = field.default if field.default is not None else ""
        assert forwarded[name] == expected, (
            f"{name}: compose default {forwarded[name]!r} != {expected!r}"
        )
