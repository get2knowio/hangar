"""Connection management (FR-021–FR-026, FR-032).

Multiple connections — including several of the same provider type — are configuration,
not code (FR-022/FR-024). Credentials are encrypted at rest via Fernet (FR-032), and a
connection captures only the least-privilege capability subset its scopes grant
(FR-026). Removing a connection drops its repos/findings/snapshots but **retains its
audit entries** with denormalized attribution (clarification).
"""

from __future__ import annotations

import hmac
from datetime import UTC, datetime
from typing import Literal

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.config import get_settings
from hangar.domain.models import Capability, ProviderConnection
from hangar.persistence import repositories as repo
from hangar.persistence.crypto import decrypt, encrypt, is_readable
from hangar.persistence.models import ConnectionRow
from hangar.providers.registry import get_provider
from hangar.services import audit

log = structlog.get_logger(__name__)


CredentialStatus = Literal["demo", "ok", "missing", "unreadable", "rejected"]


def attach_credential(connection: ProviderConnection, row: ConnectionRow) -> ProviderConnection:
    """Decrypt and attach the stored credential for live provider calls (FR-032).

    No-op for demo fixtures and for a live row with no credential (``provider_for`` then
    refuses it). Raises :class:`CredentialUnreadableError` when the ciphertext does not
    decrypt — never a silent anonymous fallback. The token lives only in memory on
    ``connection.token`` (excluded from serialization/repr).
    """
    if row.credential_ciphertext and not row.is_demo:
        connection.token = decrypt(row.credential_ciphertext)
    return connection


def credential_status(row: ConnectionRow) -> CredentialStatus:
    """Secret-free credential state of a connection (spec 003 data-model, #210).

    ``missing``/``unreadable`` are what Hangar can tell from what it stores; ``rejected`` is
    what the provider last said about a credential that still decrypts (it refused it). A
    credential that cannot even be decrypted reports ``unreadable`` first: that is the problem
    to fix, and replacing the credential clears both."""
    if row.is_demo:
        return "demo"
    if not row.credential_ciphertext:
        return "missing"
    if not is_readable(row.credential_ciphertext):
        return "unreadable"
    return "rejected" if row.credential_rejected_at is not None else "ok"


# The audit actor for a state change Hangar detected itself (a provider read), as opposed to
# one an operator caused by replacing or reconnecting the credential (#210).
SYSTEM_ACTOR = "system"
# Connection-level audit entries name no repository (the "Connection removed" convention).
_NO_REPO = "-"
CREDENTIAL_REJECTED_LABEL = "Credential rejected"
CREDENTIAL_RESTORED_LABEL = "Credential no longer rejected"


async def _audit_credential_state(
    session: AsyncSession, row: ConnectionRow, *, actor: str, entered: bool, result: str
) -> None:
    """One audit entry for a connection entering or leaving ``rejected`` (#210).

    Names only the connection and what happened: never the credential, its ciphertext or the
    provider's error body. ``record_correction`` commits, so the entry lands in the same
    commit as the state change the caller made on ``row``."""
    await audit.record_correction(
        session,
        actor=actor,
        connection_label=row.label or row.id,
        repo_id=_NO_REPO,
        check_label=CREDENTIAL_REJECTED_LABEL if entered else CREDENTIAL_RESTORED_LABEL,
        result=result[:256],
    )


async def record_credential_verdict(
    session: AsyncSession,
    connection_id: str,
    *,
    rejected: bool,
    credential_used: bytes | None,
    detected_by: str = "a provider read",
) -> None:
    """Record what the provider said about the credential a call was made with (#210).

    ``rejected=True`` marks the connection ``rejected`` (keeping the time it was FIRST
    observed); ``False`` — the provider accepted it — clears the mark. ``credential_used`` is
    the stored ciphertext the call decrypted: if the operator replaced the credential while
    the call was in flight, the verdict is about the OLD credential and is dropped, so a new
    credential is never marked rejected by a refusal it did not receive.

    A change of state (and only a change) is audited with actor ``system``; ``detected_by``
    names the read that observed it. When an entry is written it commits; otherwise the
    caller commits.
    """
    # The caller's session may hold this row from before the provider call; the race guard
    # must compare against what is stored NOW, not that stale copy. Flush first so reloading
    # it keeps the caller's own pending changes (e.g. the sync attempt summary).
    await session.flush()
    row = await session.get(ConnectionRow, connection_id, populate_existing=True)
    if row is None or row.is_demo or row.credential_ciphertext != credential_used:
        return
    if rejected:
        if row.credential_rejected_at is None:
            row.credential_rejected_at = datetime.now(UTC)
            log.warning("connection.credential_rejected", id=connection_id, by=detected_by)
            await _audit_credential_state(
                session,
                row,
                actor=SYSTEM_ACTOR,
                entered=True,
                result=(
                    f"the provider refused this connection's credential ({detected_by}); "
                    "replace the credential or reconnect"
                ),
            )
    elif row.credential_rejected_at is not None:
        row.credential_rejected_at = None
        log.info("connection.credential_accepted", id=connection_id, by=detected_by)
        await _audit_credential_state(
            session,
            row,
            actor=SYSTEM_ACTOR,
            entered=False,
            result=f"the provider accepted this connection's credential again ({detected_by})",
        )


async def record_read_verdict(
    connection: ProviderConnection, *, rejected: bool, detected_by: str
) -> None:
    """Record the provider's verdict on the credential a one-off read used (#210).

    For reads outside the poller (an agent verification, a remediation check) that hold only
    the domain connection with its decrypted credential attached. The verdict is recorded in
    its own session — so the caller's pending work is neither committed nor rolled back — and
    only while the stored credential is still the one the read used (the same race guard as
    :func:`record_credential_verdict`, which does the recording). Best effort: a failure here
    is logged and never changes the caller's own outcome.
    """
    if connection.is_demo or not connection.token:
        return
    from hangar.persistence.db import get_sessionmaker

    try:
        async with get_sessionmaker()() as session:
            row = await session.get(ConnectionRow, connection.id)
            if row is None or row.is_demo or not row.credential_ciphertext:
                return
            if not rejected and row.credential_rejected_at is None:
                return  # nothing to clear: skip the decrypt
            try:
                stored = decrypt(row.credential_ciphertext)
            except Exception:  # noqa: BLE001 - an unreadable credential is not this verdict's
                return
            if not hmac.compare_digest(stored.encode(), connection.token.encode()):
                return  # replaced while the read was in flight: the verdict is not about it
            await record_credential_verdict(
                session,
                connection.id,
                rejected=rejected,
                credential_used=row.credential_ciphertext,
                detected_by=detected_by,
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - recording must never break the read's caller
        log.warning(
            "connection.credential_verdict_failed",
            id=connection.id,
            error_type=type(exc).__name__,
        )


def webhook_secret_for(row: ConnectionRow) -> str | None:
    """The HMAC secret to verify this connection's inbound webhooks.

    A per-connection secret (stored encrypted) takes precedence; otherwise the global
    ``HANGAR_WEBHOOK_SECRET`` applies. Returns None when neither is set (fail-closed:
    the receiver then refuses the webhook rather than accepting it unsigned). A
    per-connection secret that cannot be decrypted raises — it must NOT fall back to the
    global secret, which the operator deliberately overrode for this connection."""
    if row.webhook_secret_ciphertext:
        return decrypt(row.webhook_secret_ciphertext)
    return get_settings().webhook_secret


async def list_connections(session: AsyncSession) -> list[ProviderConnection]:
    return await repo.list_connections(session)


def _slugify(label: str, provider_type: str) -> str:
    base = label.split(":")[0] if ":" in label else provider_type
    safe = "".join(ch if ch.isalnum() else "-" for ch in label.lower()).strip("-")
    return safe or f"{base}-conn"


async def _unique_id(session: AsyncSession, base: str) -> str:
    """``base``, or ``base-2``, ``base-3``… — the first id not already taken (spec 013 D6).

    Ids are slugs of the label for readability, so the same org on two hosts (github.com and a
    GHES instance) or a repeated label used to collide on the primary key and 500. Ids are
    never reused for a different connection while the first exists, so connection-scoped
    keys stay unambiguous (Constitution I). Nor is an id handed out while an agent credential
    (the service token's stored scope, or any agent token) still lists it: a credential that
    named a removed connection must never come to reach a new one (spec 008 FR-004c)."""
    from hangar.services.agent_references import referenced_ids

    referenced = await referenced_ids(session)
    candidate, n = base, 1
    while candidate in referenced or await session.get(ConnectionRow, candidate) is not None:
        n += 1
        candidate = f"{base}-{n}"
    return candidate


def selection_of(allowlist: list[str] | None) -> Literal["all", "subset", "none"]:
    """The operator's repo selection, as a structured value (spec 013 FR-010–FR-012).

    ``None`` watches every repo the credential can see, including ones that become visible
    later; an empty list watches nothing; a non-empty list watches exactly those repos."""
    if allowlist is None:
        return "all"
    return "subset" if allowlist else "none"


# Capabilities every connection gets (read + deep-link); write tiers are opt-in.
_READ_CAPS = {
    Capability.read_settings,
    Capability.read_files,
    Capability.read_alerts,
    Capability.read_org_policy,
    Capability.deep_link,
    Capability.subscribe_webhooks,
}
_WRITE_CAPS = {Capability.write_settings, Capability.open_pull_request}


async def add_connection(
    session: AsyncSession,
    *,
    provider_type: str,
    label: str,
    scope: str,
    auth_mode: str = "",
    credential: str | None = None,
    writable: bool = False,
    app_id: str | None = None,
    installation_id: int | None = None,
    webhook_secret: str | None = None,
    owner: str | None = None,
    repo_allowlist: list[str] | None = None,
    base_url: str | None = None,
    connection_id: str | None = None,
    write_capabilities: set[Capability] | None = None,
) -> ProviderConnection:
    """Add a connection. The credential is encrypted before it ever touches the DB.

    Granted capabilities are **least-privilege**: every connection gets read + deep-link
    (intersected with what the adapter can offer), and the write tiers
    (``write_settings``/``open_pull_request``) are granted ONLY when the operator
    declares the credential is writable (FR-026). We never assume a token can write just
    because the adapter *could* — a read-only PAT must register as read-only (FR-018).
    """
    # Fail closed (#205): every live connection MUST carry a credential, read-only included.
    # Demo fixtures are created only by the seed, never through this path; a credential-less
    # live connection would otherwise look like a healthy, empty connection.
    if not credential or not credential.strip():
        raise ValueError(
            "a connection requires a credential (a token, or a GitHub App private key); "
            "refusing to create a connection that cannot authenticate."
        )

    provider = get_provider(provider_type)
    offered = provider.declared_capabilities()
    granted = offered & _READ_CAPS
    if writable:
        # ``write_capabilities`` narrows the write tiers to what the credential is known to
        # grant (the App flow reads the installation's real permissions, spec 013).
        allowed = _WRITE_CAPS if write_capabilities is None else _WRITE_CAPS & write_capabilities
        granted |= offered & allowed

    ciphertext = encrypt(credential)
    webhook_ciphertext = encrypt(webhook_secret) if webhook_secret else None
    cid = connection_id or await _unique_id(session, _slugify(label, provider_type))

    row = ConnectionRow(
        id=cid,
        label=label,
        provider_type=provider_type,
        scope=scope,
        # The default auth-mode label is provided by the adapter (no platform branch here).
        auth_mode=auth_mode or provider.default_auth_mode,
        # Persist the owner explicitly (derived from the label unless given), so provider
        # API addressing no longer depends on re-parsing the display label on every read.
        owner=owner or (label.split(":")[-1] if ":" in label else label),
        # Default to github.com when unset so existing callers/connections are unchanged.
        base_url=base_url or "https://github.com",
        credential_ciphertext=ciphertext,
        webhook_secret_ciphertext=webhook_ciphertext,
        granted_capabilities=[c.value for c in granted],
        app_id=app_id,
        installation_id=installation_id,
        # None = watch all; [] = watch none; a list = exactly those repos (spec 013).
        repo_allowlist=list(repo_allowlist) if repo_allowlist is not None else None,
        last_sync_at=None,
        created_at=datetime.now(UTC),
    )
    session.add(row)
    await session.commit()
    log.info("connection.added", id=cid, provider=provider_type, writes=_writes(granted))
    return row.to_domain()


async def set_repo_allowlist(
    session: AsyncSession, connection_id: str, repos: list[str] | None
) -> ProviderConnection | None:
    """Replace a connection's repo allowlist: ``None`` ⇒ all, ``[]`` ⇒ none, a list ⇒ subset.

    Returns the updated connection, or ``None`` if it does not exist. Pruning the snapshots
    of now-excluded repos is the sync layer's job (connection-scoped), triggered by the
    caller after this commits.
    """
    row = await session.get(ConnectionRow, connection_id)
    if row is None:
        return None
    # An empty list is "none", not "all": the opposite of the operator's choice was the
    # defect (spec 013 D4). Duplicates are dropped; order is kept for display.
    row.repo_allowlist = list(dict.fromkeys(repos)) if repos is not None else None
    await session.commit()
    log.info(
        "connection.allowlist_set",
        id=connection_id,
        selection=selection_of(row.repo_allowlist),
        count=None if row.repo_allowlist is None else len(row.repo_allowlist),
    )
    return row.to_domain()


async def reconnect_connection(
    session: AsyncSession,
    row: ConnectionRow,
    *,
    credential: str,
    app_id: str,
    installation_id: int,
    write_capabilities: set[Capability] | None = None,
    actor: str | None = None,
) -> ProviderConnection:
    """Point an existing connection at a new installation/credential, keeping its id,
    selection, write grant (as far as the credential backs it) and history (spec 013 FR-008).
    Encrypts before changing any column."""
    if not credential.strip():
        raise ValueError("credential must not be blank")
    ciphertext = encrypt(credential)
    was_rejected = row.credential_rejected_at is not None
    row.credential_ciphertext = ciphertext
    row.credential_rejected_at = None  # reconnected: the old refusal is not this credential's
    row.app_id = app_id
    row.installation_id = installation_id
    if write_capabilities is not None:
        # Keep the operator's write grant only as far as the new installation backs it — a
        # connection never claims a write tier its credential cannot exercise.
        kept = [
            c
            for c in (row.granted_capabilities or [])
            if Capability(c) not in _WRITE_CAPS or Capability(c) in write_capabilities
        ]
        row.granted_capabilities = kept
    if was_rejected:
        # Leaving ``rejected`` by the operator's hand is audited (#210); commits with the change.
        await _audit_credential_state(
            session,
            row,
            actor=actor or audit.resolve_actor(),
            entered=False,
            result="connection reconnected with a new credential; the refused one is gone",
        )
    await session.commit()
    log.info("connection.reconnected", id=row.id, actor=actor, installation=installation_id)
    return row.to_domain()


async def credential_for_reuse(session: AsyncSession, source_id: str, provider_type: str) -> str:
    """Return the decrypted credential of an existing connection, for reuse on a new one.

    Fail-closed: the source must exist, be the **same provider type** (a GitHub PAT is
    meaningless to Gitea), and actually hold a credential. Raises ValueError otherwise so
    the caller returns 400 rather than silently creating a credential-less connection.
    """
    row = await session.get(ConnectionRow, source_id)
    if row is None:
        raise ValueError(f"cannot reuse credential: connection '{source_id}' does not exist")
    if row.provider_type != provider_type:
        raise ValueError(
            f"cannot reuse credential from '{source_id}': it is a {row.provider_type} "
            f"connection, not {provider_type}"
        )
    if row.is_demo or not row.credential_ciphertext:
        raise ValueError(f"cannot reuse credential from '{source_id}': it has no stored credential")
    return decrypt(row.credential_ciphertext)


async def replace_credential(
    session: AsyncSession,
    connection_id: str,
    *,
    credential: str | None = None,
    webhook_secret: str | None = None,
    clear_webhook_secret: bool = False,
    actor: str | None = None,
) -> ConnectionRow | None:
    """Replace a live connection's credential and/or replace or clear its webhook secret.

    Returns None for an unknown connection. Raises ValueError for a demo fixture (demo and
    live credentials never mix) or an empty request, and CredentialEncryptionError when no
    usable key is configured — in every refusal nothing is written.
    """
    row = await session.get(ConnectionRow, connection_id)
    if row is None:
        return None
    if row.is_demo:
        raise ValueError(
            f"'{connection_id}' is a demo fixture and cannot hold a live credential; add a "
            "real connection instead."
        )
    if not credential and not webhook_secret and not clear_webhook_secret:
        raise ValueError(
            "nothing to change: provide credential, webhook_secret or clear_webhook_secret"
        )
    if credential and not credential.strip():
        raise ValueError("credential must not be blank")
    # Encrypt everything first so a missing key refuses before any column changes.
    new_cred = encrypt(credential) if credential else None
    new_hook = encrypt(webhook_secret) if webhook_secret else None
    was_rejected = row.credential_rejected_at is not None
    if new_cred is not None:
        row.credential_ciphertext = new_cred
        # A new credential has not been refused by anyone yet (#210); the next sync says.
        row.credential_rejected_at = None
    if new_hook is not None:
        row.webhook_secret_ciphertext = new_hook
    elif clear_webhook_secret:
        row.webhook_secret_ciphertext = None
    if was_rejected and new_cred is not None:
        # Leaving ``rejected`` by the operator's hand is audited (#210); commits with the change.
        await _audit_credential_state(
            session,
            row,
            actor=actor or audit.resolve_actor(),
            entered=False,
            result="credential replaced; the refused one is gone",
        )
    await session.commit()
    hook_change = "cleared" if clear_webhook_secret else "unchanged"
    log.info(
        "connection.credential_replaced",
        id=connection_id,
        actor=actor,
        credential=new_cred is not None,
        webhook_secret="replaced" if new_hook is not None else hook_change,
    )
    return row


async def credential_counts(session: AsyncSession) -> dict[str, int]:
    """Count connections by credential status (for the access posture; no secrets)."""
    counts = {"ok": 0, "missing": 0, "unreadable": 0, "rejected": 0, "demo": 0}
    rows = (await session.execute(select(ConnectionRow))).scalars().all()
    for row in rows:
        counts[credential_status(row)] += 1
    return counts


async def remove_connection(
    session: AsyncSession, connection_id: str, *, actor: str = "unknown"
) -> None:
    """Drop the connection + repos/snapshots; audit entries are retained (clarification).

    In the same transaction its id is dropped from every agent credential that lists it (the
    service token's scope, unrevoked agent tokens), audited — so a later connection that gets
    the same id is never reached through them (``services/agent_references.py``)."""
    from hangar.services.agent_references import drop_connection

    await drop_connection(session, connection_id, actor=actor)
    await repo.delete_connection(session, connection_id)  # commits both
    log.info("connection.removed", id=connection_id, audit_retained=True)


def _writes(granted: set[Capability]) -> bool:
    return Capability.write_settings in granted or Capability.open_pull_request in granted
