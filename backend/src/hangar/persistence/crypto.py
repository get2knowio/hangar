"""Credential encryption at rest — Fernet (FR-032, research.md §5; spec 003).

Provider secrets (GitHub App private keys, webhook secrets, tokens, App-registration
secrets) are stored as Fernet ciphertext keyed on ``HANGAR_SECRET_KEY``. There is no bespoke
crypto (Constitution III).

Key handling (spec 003, research D5):

- A generated Fernet key is used verbatim (``fernet``).
- Any other secret of at least 32 characters is folded into a key with SHA-256 (``derived``)
  — kept so existing installs that pasted e.g. ``openssl rand -hex 32`` still decrypt; the
  startup gate warns and recommends rotating to a generated key.
- A set key that is neither is ``unusable`` and the startup gate refuses to start.
- No key (``missing``) lets an evaluation instance run, but every attempt to store a
  secret raises :class:`CredentialEncryptionError` (mapped to HTTP 409).

``HANGAR_SECRET_KEY_PREVIOUS`` is decrypt-only; :mod:`hangar.persistence.rotation`
re-encrypts everything under the current key at startup.

Every plaintext that passes through :func:`encrypt`/:func:`decrypt` is registered with the
log-redaction processor (:mod:`hangar.logging_redaction`) so it can never be logged verbatim.
"""

from __future__ import annotations

import base64
import hashlib
from collections import OrderedDict
from enum import StrEnum

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from hangar.config import MIN_SECRET_LENGTH, get_settings


class CredentialEncryptionError(RuntimeError):
    """No usable encryption key: a secret cannot be stored (or read)."""


class CredentialUnreadableError(CredentialEncryptionError):
    """Stored ciphertext does not decrypt with the configured key(s)."""


class CredentialMissingError(RuntimeError):
    """A live connection has no stored credential, so it cannot act (fail closed)."""


class KeyStatus(StrEnum):
    missing = "missing"
    fernet = "fernet"
    derived = "derived"
    unusable = "unusable"


def _is_fernet_key(raw: bytes) -> bool:
    try:
        Fernet(raw)
    except (ValueError, TypeError):
        return False
    return True


def classify_key(key: str | None) -> KeyStatus:
    """Classify an operator-supplied ``HANGAR_SECRET_KEY`` value (never logs it)."""
    if not key:
        return KeyStatus.missing
    if _is_fernet_key(key.encode()):
        return KeyStatus.fernet
    if len(key) >= MIN_SECRET_LENGTH:
        return KeyStatus.derived
    return KeyStatus.unusable


def _coerce_fernet_key(key: str | bytes) -> bytes:
    """Turn an operator-supplied secret into a valid Fernet key.

    A proper Fernet key is used verbatim (existing installs keep their exact key). Anything
    else is deterministically folded via SHA-256 — same input, same key, nothing to migrate.
    Usability (length) is enforced by :func:`classify_key` at startup and before storage;
    this function stays total so a short *previous* key can still decrypt during rotation.
    """
    raw = key.encode() if isinstance(key, str) else key
    if _is_fernet_key(raw):
        return raw
    return base64.urlsafe_b64encode(hashlib.sha256(raw).digest())


# --- redaction registry (bounded; most recent plaintexts) ---------------------------------

_REDACT_MAX = 256
_redact: OrderedDict[str, None] = OrderedDict()


def register_secret(value: str | None) -> None:
    """Remember a secret value so the log processor replaces it with ``[redacted]``."""
    if not value or len(value) < 8:
        return
    _redact[value] = None
    _redact.move_to_end(value)
    while len(_redact) > _REDACT_MAX:
        _redact.popitem(last=False)


def registered_secrets() -> list[str]:
    return list(_redact)


# --- Fernet ---------------------------------------------------------------------------------


def _primary() -> Fernet:
    key = get_settings().secret_key
    status = classify_key(key)
    if status is KeyStatus.missing or key is None:
        raise CredentialEncryptionError(
            "HANGAR_SECRET_KEY is not set, so Hangar cannot store or read provider credentials. "
            "Generate one with: python -c 'from cryptography.fernet import Fernet; "
            "print(Fernet.generate_key().decode())', set it, and restart."
        )
    if status is KeyStatus.unusable:
        raise CredentialEncryptionError(
            f"HANGAR_SECRET_KEY is not usable (not a Fernet key and shorter than "
            f"{MIN_SECRET_LENGTH} characters). Generate a Fernet key and restart."
        )
    return Fernet(_coerce_fernet_key(key))


def _reader() -> MultiFernet:
    keys = [_primary()]
    previous = get_settings().secret_key_previous
    if previous:
        keys.append(Fernet(_coerce_fernet_key(previous)))
    return MultiFernet(keys)


def can_store() -> bool:
    """True when a usable key is configured (secrets may be stored)."""
    return classify_key(get_settings().secret_key) in {KeyStatus.fernet, KeyStatus.derived}


def encrypt(plaintext: str) -> bytes:
    """Encrypt a secret for storage. Raises :class:`CredentialEncryptionError` without a key."""
    register_secret(plaintext)
    return _primary().encrypt(plaintext.encode())


def decrypt(ciphertext: bytes) -> str:
    """Decrypt a stored secret with the current (then previous) key.

    Raises :class:`CredentialUnreadableError` when neither key reads it, and
    :class:`CredentialEncryptionError` when no usable key is configured. Messages never
    include ciphertext or key material.
    """
    try:
        plaintext = _reader().decrypt(ciphertext).decode()
    except InvalidToken as exc:
        raise CredentialUnreadableError(
            "A stored credential cannot be decrypted with the configured HANGAR_SECRET_KEY. "
            "Restore the key it was stored under (or set it as HANGAR_SECRET_KEY_PREVIOUS), "
            "or replace the credential."
        ) from exc
    register_secret(plaintext)
    return plaintext


def is_readable(ciphertext: bytes) -> bool:
    """Whether stored ciphertext decrypts (without returning or registering the plaintext)."""
    try:
        _reader().decrypt(ciphertext)
    except (InvalidToken, CredentialEncryptionError):
        return False
    return True


def rotate(ciphertext: bytes) -> bytes:
    """Re-encrypt ciphertext under the current key (MultiFernet.rotate). Raises if unreadable."""
    try:
        return _reader().rotate(ciphertext)
    except InvalidToken as exc:
        raise CredentialUnreadableError("stored credential is unreadable") from exc


def generate_key() -> str:
    """Generate a fresh Fernet key (used by setup docs/tests)."""
    return Fernet.generate_key().decode()
