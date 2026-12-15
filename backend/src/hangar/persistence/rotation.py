"""Startup re-encryption under the current key (spec 003 FR-017, key replacement).

When ``HANGAR_SECRET_KEY_PREVIOUS`` is set, every stored secret that the previous key (or
the current one) can read is re-encrypted under the current ``HANGAR_SECRET_KEY``. Covers all
five ciphertext columns: connection credential and webhook secret, and the GitHub App
registration's private key, webhook secret and client secret. Ciphertext that neither key
reads is left untouched and counted as unreadable. Only counts are logged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.config import get_settings
from hangar.persistence.crypto import CredentialUnreadableError, can_store, rotate
from hangar.persistence.models import ConnectionRow, GitHubAppRegistration

log = structlog.get_logger(__name__)

_COLUMNS: tuple[tuple[type, tuple[str, ...]], ...] = (
    (ConnectionRow, ("credential_ciphertext", "webhook_secret_ciphertext")),
    (
        GitHubAppRegistration,
        ("private_key_ciphertext", "webhook_secret_ciphertext", "client_secret_ciphertext"),
    ),
)


@dataclass(slots=True)
class RotationResult:
    rotated: int = 0
    unreadable: int = 0


async def rotate_stored_secrets(session: AsyncSession) -> RotationResult | None:
    """Re-encrypt every stored secret under the current key. No-op without a previous key."""
    settings = get_settings()
    if not settings.secret_key_previous or not can_store():
        return None
    result = RotationResult()
    for model, columns in _COLUMNS:
        rows: list[Any] = list((await session.execute(select(model))).scalars().all())
        for row in rows:
            for column in columns:
                value = getattr(row, column)
                if not value:
                    continue
                try:
                    setattr(row, column, rotate(value))
                    result.rotated += 1
                except CredentialUnreadableError:
                    result.unreadable += 1
    await session.commit()
    log.info("crypto.rotated", rotated=result.rotated, unreadable=result.unreadable)
    return result
