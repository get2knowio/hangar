"""The agent channel's on/off switch (MCP, spec 008/016), resolved on every request.

Three inputs decide whether ``/mcp`` and ``/api/v1/agent/`` accept agent tokens:

1. ``HANGAR_AGENT_ACCESS_LOCKED=true`` — the host operator made ``HANGAR_AGENT_ACCESS`` final.
   The environment value decides, a choice stored in Hangar is ignored, and switching it in
   Hangar is refused. (The lock only takes control away from the UI; it never opens anything.)
2. Otherwise a choice an admitted operator stored on the Providers screen (the
   ``install_settings`` row ``agent_access_enabled``) wins.
3. With no stored choice, ``HANGAR_AGENT_ACCESS`` decides — so an install that never touches
   the switch behaves exactly as it did when the variable was the only control.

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
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.agent_contract import AgentAccessSetting, AgentAccessSource
from hangar.auth.agent_tokens import MCP_PATH
from hangar.config import Settings
from hangar.persistence.models import AgentTokenRow, InstallSettingRow
from hangar.services import audit

log = structlog.get_logger(__name__)

SETTING_KEY = "agent_access_enabled"
# Install-level audit entries name no connection and no repository.
AUDIT_LABEL = "Agent access"
AUDIT_NO_REPO = "-"
TURNED_ON_LABEL = "Agent access turned on"
TURNED_OFF_LABEL = "Agent access turned off"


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

    def to_contract(self) -> AgentAccessSetting:
        return AgentAccessSetting(
            enabled=self.enabled,
            source=self.source,
            environment_default=self.environment_default,
            locked=self.locked,
            updated_at=self.updated_at,
            updated_by=self.updated_by,
            mcp_path=MCP_PATH,
        )

    def how_to_enable(self) -> str:
        """The action an agent (or operator) is told when the channel is off."""
        if self.locked:
            return (
                "The host operator turned agent access off and locked it "
                "(HANGAR_AGENT_ACCESS_LOCKED); ask them to set HANGAR_AGENT_ACCESS=true and "
                "restart Hangar."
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
    if row is None or not isinstance(row.value, bool):
        # Only a real boolean the switch wrote counts; anything else is not a choice.
        return AgentAccessState(env, AgentAccessSource.environment, env, False)
    return AgentAccessState(
        row.value,
        AgentAccessSource.hangar,
        env,
        False,
        updated_at=_aware(row.updated_at),
        updated_by=row.updated_by,
    )


async def switch(
    session: AsyncSession, settings: Settings, *, enabled: bool, actor: str
) -> AgentAccessState:
    """Store an operator's choice and audit it; a no-op when nothing would change.

    Raises :class:`AgentAccessLocked` when the host operator locked the switch. Switching to
    the state already in effect stores nothing and writes no audit entry, so the history only
    ever records real changes (Constitution VIII).
    """
    if settings.agent_access_locked:
        raise AgentAccessLocked
    current = await resolve(session, settings)
    if current.enabled == enabled:
        return current
    now = datetime.now(UTC)
    row = await session.get(InstallSettingRow, SETTING_KEY)
    if row is None:
        row = InstallSettingRow(key=SETTING_KEY, value=enabled, updated_at=now, updated_by=actor)
        session.add(row)
    else:
        row.value = enabled
        row.updated_at = now
        row.updated_by = actor
    if enabled:
        result = (
            "turned on in Hangar: /mcp and /api/v1/agent/ accept operator-issued agent tokens "
            "(scoped, expiring, revocable)"
        )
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
    # record_correction commits: the stored choice and its audit entry land together.
    await audit.record_correction(
        session,
        actor=actor,
        connection_label=AUDIT_LABEL,
        repo_id=AUDIT_NO_REPO,
        check_label=TURNED_ON_LABEL if enabled else TURNED_OFF_LABEL,
        result=result[:256],
    )
    log.info("agent_access.switched", enabled=enabled, actor=actor)
    return AgentAccessState(
        enabled, AgentAccessSource.hangar, settings.agent_access, False, now, actor
    )
