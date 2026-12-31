"""The agent channel's on/off switch (MCP, spec 008/016), resolved on every request.

Three inputs decide whether ``/mcp`` and ``/api/v1/agent/`` accept agent tokens:

1. ``HANGAR_AGENT_ACCESS_LOCKED=true`` — the host operator made ``HANGAR_AGENT_ACCESS`` final.
   The environment value decides, a choice stored in Hangar is ignored, and switching it in
   Hangar is refused. (The lock only takes control away from the UI; it never opens anything.)
2. Otherwise a choice an admitted operator stored on the Providers screen (the
   ``install_settings`` row ``agent_access_enabled``) wins. A row that is present but does not
   hold a boolean is NOT a choice and NOT a reason to fall back to the variable: the channel
   is refused (fail closed, source ``invalid``) until an operator switches it again.
3. With no stored row at all, ``HANGAR_AGENT_ACCESS`` decides — so an install that never
   touches the switch behaves exactly as it did when the variable was the only control.

Once a choice is stored, changing or unsetting ``HANGAR_AGENT_ACCESS`` no longer changes the
channel; only the switch, or the lock, does. Locking does not delete a stored choice either:
unlocking brings it back (startup warns while the two disagree).

Nothing here is cached: the middleware reads the state on each agent request, so switching the
channel off refuses the very next call, with no restart, in every worker. Turning it off
deletes no token — tokens are *suspended* and work again if the channel is switched back on
(revoke a token to end it for good).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.agent_contract import AgentAccessSetting, AgentAccessSource, AgentAuthMode
from hangar.auth.agent_tokens import MCP_PATH
from hangar.config import Settings
from hangar.persistence.models import AgentTokenRow, InstallSettingRow
from hangar.services import audit
from hangar.services.service_token_scope import ServiceTokenScopeState

log = structlog.get_logger(__name__)

SETTING_KEY = "agent_access_enabled"
# Install-level audit entries name no connection and no repository.
AUDIT_LABEL = "Agent access"
AUDIT_NO_REPO = "-"
TURNED_ON_LABEL = "Agent access turned on"
TURNED_OFF_LABEL = "Agent access turned off"
# An explicit choice stored without changing the effective state (it was following the
# variable, or the stored value was unreadable): pinned against a later change of the variable.
PINNED_ON_LABEL = "Agent access pinned on"
PINNED_OFF_LABEL = "Agent access pinned off"


class AgentAccessLocked(Exception):
    """The host operator locked the switch (``HANGAR_AGENT_ACCESS_LOCKED``)."""


@dataclass(frozen=True, slots=True)
class AgentAccessState:
    enabled: bool
    source: AgentAccessSource
    environment_default: bool
    locked: bool
    updated_at: datetime | None = None
    updated_by: str | None = None

    def to_contract(
        self, settings: Settings, scope: ServiceTokenScopeState | None
    ) -> AgentAccessSetting:
        """The contract view. ``scope`` is the service token's stored scope
        (``services/service_token_scope.py``), passed whenever the token is configured."""
        configured = settings.agent_service_token is not None and scope is not None
        return AgentAccessSetting(
            enabled=self.enabled,
            source=self.source,
            environment_default=self.environment_default,
            locked=self.locked,
            updated_at=self.updated_at,
            updated_by=self.updated_by,
            mcp_path=MCP_PATH,
            service_token_configured=settings.agent_service_token is not None,
            service_token_verify=configured and scope is not None and scope.verify,
            agent_auth=settings.agent_auth,
            service_token_scope=scope.to_contract() if configured and scope else None,
            platform_peers_configured=bool(settings.agent_platform_peer_networks),
        )

    def how_to_enable(self) -> str:
        """The action an agent (or operator) is told when the channel is off."""
        if self.locked:
            return (
                "The host operator turned agent access off and locked it "
                "(HANGAR_AGENT_ACCESS_LOCKED); ask them to set HANGAR_AGENT_ACCESS=true and "
                "restart Hangar."
            )
        if self.source is AgentAccessSource.invalid:
            return (
                "The stored agent access choice is unreadable, so the channel is refused; ask a "
                "Hangar operator to switch agent access on again (Providers → Agent access)."
            )
        return "Ask a Hangar operator to turn agent access on (Providers → Agent access)."


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


async def resolve(session: AsyncSession, settings: Settings) -> AgentAccessState:
    """The agent channel's effective state right now (one primary-key read, never cached)."""
    env = settings.agent_access
    if settings.agent_access_locked:
        return AgentAccessState(env, AgentAccessSource.environment, env, True)
    row = await session.get(InstallSettingRow, SETTING_KEY, populate_existing=True)
    return _state_from_row(row, settings)


def _state_from_row(row: InstallSettingRow | None, settings: Settings) -> AgentAccessState:
    """The unlocked state a stored row (or its absence) gives."""
    env = settings.agent_access
    if row is None:
        return AgentAccessState(env, AgentAccessSource.environment, env, False)
    if not isinstance(row.value, bool):
        # A row is there, so someone stored a choice; it is just not one we can read. Falling
        # back to the variable could reopen a channel an operator closed — refuse instead.
        log.warning(
            "agent_access.stored_value_invalid",
            stored_type=type(row.value).__name__,
            action="the agent channel is refused until an operator switches it on the "
            "Providers screen",
        )
        return AgentAccessState(
            False,
            AgentAccessSource.invalid,
            env,
            False,
            updated_at=_aware(row.updated_at),
            updated_by=row.updated_by,
        )
    return AgentAccessState(
        row.value,
        AgentAccessSource.hangar,
        env,
        False,
        updated_at=_aware(row.updated_at),
        updated_by=row.updated_by,
    )


async def locked_conflict(session: AsyncSession, settings: Settings) -> str | None:
    """A warning when the lock hides a stored choice that differs from the locked value.

    The lock ignores a stored choice but does not delete it, so removing the lock brings that
    choice back. Startup says so while the two disagree; ``None`` when they agree (or nothing
    is stored, or the switch is not locked).
    """
    if not settings.agent_access_locked:
        return None
    row = await session.get(InstallSettingRow, SETTING_KEY, populate_existing=True)
    if row is None:
        return None
    env = settings.agent_access
    if isinstance(row.value, bool) and row.value == env:
        return None
    stored = (
        f"turned {'on' if row.value else 'off'} in Hangar by {row.updated_by}"
        if isinstance(row.value, bool)
        else "unreadable (agent access would be refused)"
    )
    return (
        f"HANGAR_AGENT_ACCESS_LOCKED keeps agent access {'on' if env else 'off'} "
        f"(HANGAR_AGENT_ACCESS={str(env).lower()}), but the choice stored in Hangar is "
        f"{stored}. Removing the lock brings the stored choice back; switch it on the "
        "Providers screen first (before locking) or after unlocking if that is not what you "
        "want."
    )


async def switch(
    session: AsyncSession, settings: Settings, *, enabled: bool, actor: str
) -> AgentAccessState:
    """Store an operator's choice and audit it; a no-op when that choice is already stored.

    Raises :class:`AgentAccessLocked` when the host operator locked the switch. A choice equal
    to one already stored stores nothing and writes no audit entry, so the history only ever
    records something that happened (Constitution VIII). While the state follows the variable
    (or the stored value is unreadable), the choice IS stored even when it matches the current
    state — it pins the channel against a later change of ``HANGAR_AGENT_ACCESS`` — and that
    is audited as a pin.

    Two operators switching at once (the first choice ever, two inserts of the same key) is
    retried once from a fresh read: the loser then sees the winner's row and either stores
    over it or, if it chose the same, does nothing — never a 500, never a duplicate audit.
    """
    if settings.agent_access_locked:
        raise AgentAccessLocked
    try:
        return await _switch_once(session, settings, enabled=enabled, actor=actor)
    except IntegrityError:
        await session.rollback()
        log.info("agent_access.switch_retried", actor=actor)
        return await _switch_once(session, settings, enabled=enabled, actor=actor)


async def _switch_once(
    session: AsyncSession, settings: Settings, *, enabled: bool, actor: str
) -> AgentAccessState:
    # ONE read decides both what is in effect and whether to insert or update; a second read
    # could see another operator's commit and record a change that already happened.
    row = await session.get(InstallSettingRow, SETTING_KEY, populate_existing=True)
    current = _state_from_row(row, settings)
    if current.source is AgentAccessSource.hangar and current.enabled == enabled:
        return current
    changed = current.enabled != enabled
    now = datetime.now(UTC)
    if row is None:
        row = InstallSettingRow(key=SETTING_KEY, value=enabled, updated_at=now, updated_by=actor)
        session.add(row)
    else:
        row.value = enabled
        row.updated_at = now
        row.updated_by = actor
    if not changed:
        was = (
            "an unreadable stored value (agent access was refused)"
            if current.source is AgentAccessSource.invalid
            else f"HANGAR_AGENT_ACCESS={str(current.environment_default).lower()}"
        )
        result = (
            f"pinned {'on' if enabled else 'off'} in Hangar: was following {was}; the variable "
            "no longer changes it"
        )
        label = PINNED_ON_LABEL if enabled else PINNED_OFF_LABEL
    elif enabled:
        result = (
            "turned on in Hangar: /mcp and /api/v1/agent/ accept only the service token; agent "
            "access is managed by the authenticating platform (HANGAR_AGENT_AUTH=platform)"
            if settings.agent_auth is AgentAuthMode.platform
            else "turned on in Hangar: /mcp and /api/v1/agent/ accept operator-issued agent "
            "tokens (scoped, expiring, revocable)"
        )
        label = TURNED_ON_LABEL
    else:
        rows = (
            (await session.execute(select(AgentTokenRow).where(AgentTokenRow.revoked_at.is_(None))))
            .scalars()
            .all()
        )
        live = sum(1 for r in rows if _aware(r.expires_at) > now)
        result = (
            f"turned off in Hangar: /mcp and /api/v1/agent/ refuse every agent token; "
            f"{live} unrevoked, unexpired token(s) suspended, not deleted"
        )
        label = TURNED_OFF_LABEL
    # record_correction commits: the stored choice and its audit entry land together (and a
    # lost insert race rolls both back).
    await audit.record_correction(
        session,
        actor=actor,
        connection_label=AUDIT_LABEL,
        repo_id=AUDIT_NO_REPO,
        check_label=label,
        result=result[:256],
    )
    log.info("agent_access.switched", enabled=enabled, changed=changed, actor=actor)
    return AgentAccessState(
        enabled, AgentAccessSource.hangar, settings.agent_access, False, now, actor
    )
