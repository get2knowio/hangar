"""Log redaction (spec 003 FR-023): no configured secret or credential reaches a log line.

A structlog processor that replaces, in every string value of an event (recursively through
dicts/lists), each configured secret value and each plaintext that passed through
:mod:`hangar.persistence.crypto` with ``[redacted]``. Defense in depth: call sites still
avoid logging secrets, but an exception message that happens to echo one (an httpx error
with a URL carrying a token, a library error quoting its input) is caught here.
"""

from __future__ import annotations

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
