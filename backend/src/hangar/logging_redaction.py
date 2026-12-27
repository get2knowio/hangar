"""Log redaction (spec 003 FR-023): no configured secret or credential reaches a log line.

A structlog processor that replaces, in every string value of an event (recursively through
dicts/lists), each configured secret value and each plaintext that passed through
:mod:`hangar.persistence.crypto` with ``[redacted]``. Defense in depth: call sites still
avoid logging secrets, but an exception message that happens to echo one (an httpx error
with a URL carrying a token, a library error quoting its input) is caught here.
"""

from __future__ import annotations

import re
from collections.abc import MutableMapping
from typing import Any

from hangar.config import get_settings
from hangar.persistence.crypto import registered_secrets

REDACTED = "[redacted]"

# Settings whose values are secrets.
SECRET_SETTINGS = (
    "secret_key",
    "secret_key_previous",
    "session_secret",
    "trusted_proxy_secret",
    "oidc_client_secret",
    "webhook_secret",
    "postgres_password",
    "agent_service_token",
)


def configured_secrets() -> list[str]:
    try:
        settings = get_settings()
    except Exception:  # noqa: BLE001 — a log line must never fail on settings that won't load
        # (e.g. the startup refusal itself is being logged); registered plaintexts still apply.
        return []
    values = [getattr(settings, name) for name in SECRET_SETTINGS]
    return [v for v in values if isinstance(v, str) and len(v) >= 8]


def _secrets() -> list[str]:
    # Longest first so a secret containing another is replaced whole.
    return sorted({*configured_secrets(), *registered_secrets()}, key=len, reverse=True)


def redact_text(text: str, secrets: list[str] | None = None) -> str:
    for secret in secrets if secrets is not None else _secrets():
        if secret in text:
            text = text.replace(secret, REDACTED)
    return text


# ``scheme://user:secret@host`` — credentials embedded in a URL an error message echoes.
_URL_USERINFO = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/@\s]+@")


def redact_detail(text: str, *, limit: int = 240) -> str:
    """A stored, operator-visible detail (audit result, bulk target detail), made safe.

    Replaces every configured and decrypted secret, strips URL userinfo, and bounds the
    length. Applied BEFORE a provider's error text is persisted (spec 011 FR-011), so a
    message that echoes a token never reaches the database or the UI.
    """
    cleaned = _URL_USERINFO.sub(r"\1[redacted]@", redact_text(text))
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _scrub(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, dict):
        return {k: _scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return type(value)(_scrub(v, secrets) for v in value)
    return value


def redact_processor(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    secrets = _secrets()
    if not secrets:
        return event_dict
    for key, value in list(event_dict.items()):
        event_dict[key] = _scrub(value, secrets)
    return event_dict
