"""Encryption-key usability and redaction registry (spec 003 FR-015/FR-016, research D5/D8)."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from hangar.config import Settings, set_settings
from hangar.logging_redaction import REDACTED, redact_processor, redact_text
from hangar.persistence.crypto import (
    CredentialEncryptionError,
    CredentialUnreadableError,
    KeyStatus,
    can_store,
    classify_key,
    decrypt,
    encrypt,
    is_readable,
    registered_secrets,
)


@pytest.fixture(autouse=True)
def _restore():
    yield
    set_settings(Settings())


def test_classification() -> None:
    assert classify_key(None) is KeyStatus.missing
    assert classify_key("") is KeyStatus.missing
    assert classify_key(Fernet.generate_key().decode()) is KeyStatus.fernet
    assert classify_key("a" * 64) is KeyStatus.derived
    assert classify_key("a" * 31) is KeyStatus.unusable


def test_missing_key_refuses_encrypt_with_actionable_message() -> None:
    set_settings(Settings(secret_key=None))
    assert can_store() is False
    with pytest.raises(CredentialEncryptionError, match="HANGAR_SECRET_KEY is not set"):
        encrypt("anything-secret")


def test_unusable_key_refuses_encrypt() -> None:
    set_settings(Settings(secret_key="short"))
    with pytest.raises(CredentialEncryptionError, match="not usable"):
        encrypt("anything-secret")


def test_wrong_key_is_unreadable_and_message_is_safe() -> None:
    set_settings(Settings(secret_key=Fernet.generate_key().decode()))
    ct = encrypt("plain-credential-value")
    set_settings(Settings(secret_key=Fernet.generate_key().decode()))
    assert is_readable(ct) is False
    with pytest.raises(CredentialUnreadableError) as exc:
        decrypt(ct)
    assert ct.decode() not in str(exc.value)
    assert "plain-credential-value" not in str(exc.value)


def test_short_previous_key_still_decrypts_legacy_data() -> None:
    """A legacy short key can live on as HANGAR_SECRET_KEY_PREVIOUS (decrypt-only)."""
    from cryptography.fernet import Fernet as F

    from hangar.persistence.crypto import _coerce_fernet_key

    legacy = "legacy-short"
    ct = F(_coerce_fernet_key(legacy)).encrypt(b"old-credential")
    set_settings(Settings(secret_key=Fernet.generate_key().decode(), secret_key_previous=legacy))
    assert decrypt(ct) == "old-credential"


def test_encrypted_and_decrypted_values_are_registered_for_redaction() -> None:
    set_settings(Settings(secret_key=Fernet.generate_key().decode()))
    decrypt(encrypt("registered-credential-123"))
    assert "registered-credential-123" in registered_secrets()
    assert redact_text("error: registered-credential-123 rejected") == f"error: {REDACTED} rejected"


def test_processor_redacts_configured_secrets_recursively() -> None:
    set_settings(
        Settings(
            trusted_proxy_secret="proxy-secret-value-xyz", oidc_client_secret="oidc-client-xyz"
        )
    )
    event = {
        "event": "x",
        "error": "header proxy-secret-value-xyz leaked",
        "nested": {"list": ["oidc-client-xyz"], "n": 3},
    }
    out = redact_processor(None, "warning", event)
    assert "proxy-secret-value-xyz" not in str(out)
    assert "oidc-client-xyz" not in str(out)
    assert out["nested"]["n"] == 3


def test_processor_survives_settings_that_fail_to_load(monkeypatch: pytest.MonkeyPatch) -> None:
    """Logging the startup refusal must not itself crash on unloadable settings (review fix)."""
    import hangar.logging_redaction as redaction

    def boom() -> Settings:
        raise RuntimeError("settings invalid")

    monkeypatch.setattr(redaction, "get_settings", boom)
    event = {"event": "startup.refused", "detail": "plain"}
    assert redact_processor(None, "error", event) == {"event": "startup.refused", "detail": "plain"}
