"""What the service token (``HANGAR_AGENT_SERVICE_TOKEN``) may reach, resolved on every request.

The service token is one long-lived secret for an MCP front end or an authenticating platform
in front of Hangar. An admitted operator can narrow it on the Providers screen:

- **connections** — every connection (the default; one added later is in view on the next
  call) or a chosen list of connection ids. An id that names no connection matches nothing:
  the narrowing is the principal's ``connection_ids``, the very path
  that scopes an issued token, so every agent route and MCP tool applies it.
- **verify** — whether it may request verifications (fresh provider reads). Until a choice is
  stored, ``HANGAR_AGENT_SERVICE_TOKEN_VERIFY`` decides. With
  ``HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED=true`` the variable is final: a stored verify
  choice is ignored and changing it is refused. Never ``fix:pr``.

Removing a connection drops its id from the stored scope in the same transaction (audited;
``services/agent_references.py``), and Hangar never hands a new connection an id the scope
still lists, so a listed id can never come to mean a different connection.

The choice lives in ONE ``install_settings`` row (``agent_service_token_scope``), so a single
read decides both. With no row the defaults above apply. A row that is present but unreadable
is not a choice and not a reason to fall back to the defaults: the service token then reaches
no connection and may not verify (fail closed, source ``invalid``) until an operator stores a
scope again. Each stored change writes one audit entry; storing the scope already stored
changes nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.agent_contract import AgentAccessSource, AgentScope, ServiceTokenScope
from hangar.config import Settings
from hangar.persistence.models import InstallSettingRow
from hangar.services import audit

log = structlog.get_logger(__name__)

SETTING_KEY = "agent_service_token_scope"
AUDIT_LABEL = "Agent access"
AUDIT_NO_REPO = "-"
CHANGED_LABEL = "Service token scope changed"
VERIFY_LOCKED_CODE = "service_token_verify_locked"


class ServiceTokenNotConfigured(Exception):
    """``HANGAR_AGENT_SERVICE_TOKEN`` is unset, so there is nothing to scope."""


class ServiceTokenVerifyLocked(Exception):
    """``HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED``: verify cannot be changed in Hangar."""


@dataclass(frozen=True, slots=True)
class ServiceTokenScopeState:
    source: AgentAccessSource
    # ``None`` means every connection that exists at request time.
    connection_ids: tuple[str, ...] | None
    verify: bool
    environment_verify: bool
    updated_at: datetime | None = None
    updated_by: str | None = None
    verify_locked: bool = False

    @property
    def all_connections(self) -> bool:
        return self.connection_ids is None

    def scopes(self) -> frozenset[AgentScope]:
        """The service token's scopes under this state: findings:read, plus verify if allowed.
        Never fix:pr."""
        base = frozenset({AgentScope.findings_read})
        return base | {AgentScope.verify} if self.verify else base

    def narrow(self, existing: list[str]) -> tuple[str, ...]:
        """The connections it may read, given the ids that exist now (sorted, as ``existing``)."""
        if self.connection_ids is None:
            return tuple(existing)
        allowed = set(self.connection_ids)
        return tuple(c for c in existing if c in allowed)

    def to_contract(self) -> ServiceTokenScope:
        return ServiceTokenScope(
            source=self.source,
            all_connections=self.all_connections,
            connection_ids=list(self.connection_ids or ()),
            verify=self.verify,
            environment_verify=self.environment_verify,
            verify_locked=self.verify_locked,
            updated_at=self.updated_at,
            updated_by=self.updated_by,
        )


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def stored_connection_ids(value: Any) -> tuple[str, ...] | None:
    """The connection ids a stored value lists (``None`` when it lists none or is unreadable)."""
    parsed = _parse(value)
    return parsed[0] if parsed is not None else None


def _parse(value: Any) -> tuple[tuple[str, ...] | None, bool] | None:
    """``(connection_ids, verify)`` from a stored value, or ``None`` when it is unreadable."""
    if not isinstance(value, dict) or set(value) != {"connection_ids", "verify"}:
        return None
    verify = value["verify"]
    ids = value["connection_ids"]
    if not isinstance(verify, bool):
        return None
    if ids is None:
        return None, verify
    if not isinstance(ids, list) or not all(isinstance(i, str) and i for i in ids):
        return None
    return tuple(ids), verify


def _state_from_row(row: InstallSettingRow | None, settings: Settings) -> ServiceTokenScopeState:
    env_verify = settings.agent_service_token_verify
    locked = settings.agent_service_token_verify_locked
    if row is None:
        return ServiceTokenScopeState(
            AgentAccessSource.environment, None, env_verify, env_verify, verify_locked=locked
        )
    parsed = _parse(row.value)
    if parsed is None:
        log.warning(
            "service_token_scope.stored_value_invalid",
            stored_type=type(row.value).__name__,
            action="the service token reaches no connection and may not verify until an "
            "operator stores its scope on the Providers screen",
        )
        return ServiceTokenScopeState(
            AgentAccessSource.invalid,
            (),
            False,
            env_verify,
            updated_at=_aware(row.updated_at),
            updated_by=row.updated_by,
            verify_locked=locked,
        )
    ids, verify = parsed
    return ServiceTokenScopeState(
        AgentAccessSource.hangar,
        ids,
        env_verify if locked else verify,
        env_verify,
        updated_at=_aware(row.updated_at),
        updated_by=row.updated_by,
        verify_locked=locked,
    )


async def resolve(session: AsyncSession, settings: Settings) -> ServiceTokenScopeState:
    """The service token's scope right now (one primary-key read, never cached)."""
    row = await session.get(InstallSettingRow, SETTING_KEY, populate_existing=True)
    return _state_from_row(row, settings)


def _describe(ids: tuple[str, ...] | None, verify: bool) -> str:
    where = "every connection" if ids is None else (", ".join(ids) or "no connection")
    return f"reads {where}; {'may' if verify else 'may not'} verify"


async def store(
    session: AsyncSession,
    settings: Settings,
    *,
    connection_ids: list[str] | None,
    verify: bool,
    actor: str,
) -> ServiceTokenScopeState:
    """Store an operator's scope for the service token and audit it; a no-op when that scope is
    already stored. ``connection_ids`` ``None`` means every connection.

    Raises :class:`ServiceTokenNotConfigured` when ``HANGAR_AGENT_SERVICE_TOKEN`` is unset.
    Two operators storing at once (two inserts of the same key) is retried once from a fresh
    read, as the agent-access switch does: never a 500, never a duplicate audit entry.
    """
    if settings.agent_service_token is None:
        raise ServiceTokenNotConfigured
    if settings.agent_service_token_verify_locked and verify != settings.agent_service_token_verify:
        raise ServiceTokenVerifyLocked
    ids = None if connection_ids is None else tuple(sorted(set(connection_ids)))
    try:
        return await _store_once(session, settings, ids=ids, verify=verify, actor=actor)
    except IntegrityError:
        await session.rollback()
        log.info("service_token_scope.store_retried", actor=actor)
        return await _store_once(session, settings, ids=ids, verify=verify, actor=actor)


async def _store_once(
    session: AsyncSession,
    settings: Settings,
    *,
    ids: tuple[str, ...] | None,
    verify: bool,
    actor: str,
) -> ServiceTokenScopeState:
    # ONE read decides both what is in effect and whether to insert or update.
    row = await session.get(InstallSettingRow, SETTING_KEY, populate_existing=True)
    current = _state_from_row(row, settings)
    if (
        current.source is AgentAccessSource.hangar
        and current.connection_ids == ids
        and current.verify == verify
    ):
        return current
    value = {"connection_ids": None if ids is None else list(ids), "verify": verify}
    now = datetime.now(UTC)
    if row is None:
        row = InstallSettingRow(key=SETTING_KEY, value=value, updated_at=now, updated_by=actor)
        session.add(row)
    else:
        row.value = value
        row.updated_at = now
        row.updated_by = actor
    was = (
        "an unreadable stored scope (no connection, no verify)"
        if current.source is AgentAccessSource.invalid
        else _describe(current.connection_ids, current.verify)
    )
    result = f"service token now {_describe(ids, verify)} (was: {was}); never fix:pr"
    # record_correction commits: the stored scope and its audit entry land together.
    await audit.record_correction(
        session,
        actor=actor,
        connection_label=AUDIT_LABEL,
        repo_id=AUDIT_NO_REPO,
        check_label=CHANGED_LABEL,
        result=result[:256],
    )
    log.info(
        "service_token_scope.stored",
        all_connections=ids is None,
        connections=len(ids) if ids is not None else None,
        verify=verify,
        actor=actor,
    )
    return ServiceTokenScopeState(
        AgentAccessSource.hangar,
        ids,
        verify,
        settings.agent_service_token_verify,
        now,
        actor,
        verify_locked=settings.agent_service_token_verify_locked,
    )
