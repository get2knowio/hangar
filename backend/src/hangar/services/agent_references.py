"""Agent credentials that name connections by id, kept honest when a connection is removed.

Connection ids are readable slugs of the label (``services/connections.py``), so a connection
created after another was removed can get the very same id. An agent credential that still
listed the old id — the service token's stored scope (``services/service_token_scope.py``) or an
issued token's ``connection_ids`` / ``repos`` — would then silently reach the NEW connection,
which nobody granted (spec 008 FR-004c; Constitution III). Two guards, belt and braces:

1. :func:`drop_connection` — when a connection is removed, its id is dropped from the stored
   scope and from every unrevoked issued token, with one audit entry each, in the SAME
   transaction as the removal (the caller commits once).
2. :func:`referenced_ids` — the ids any stored scope or token (revoked ones included) still
   lists; ``_unique_id`` never hands one of them to a new connection.
"""

from __future__ import annotations

from datetime import UTC, datetime

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.persistence.models import AgentTokenRow, AuditRow, InstallSettingRow
from hangar.services import service_token_scope

log = structlog.get_logger(__name__)

AUDIT_LABEL = "Agent access"
SCOPE_DROPPED_LABEL = service_token_scope.CHANGED_LABEL
TOKEN_DROPPED_LABEL = "Agent token connection dropped"


def _audit(session: AsyncSession, *, actor: str, repo_id: str, label: str, result: str) -> None:
    # Added, not committed: it lands with the connection's removal or not at all.
    session.add(
        AuditRow(
            timestamp=datetime.now(UTC),
            connection_label=AUDIT_LABEL,
            actor=actor,
            repo_id=repo_id,
            check_label=label,
            result=result[:256],
            pr_url=None,
            check_id=None,
            outcome=None,
        )
    )


async def drop_connection(session: AsyncSession, connection_id: str, *, actor: str) -> None:
    """Remove ``connection_id`` from every agent credential that lists it (no commit)."""
    now = datetime.now(UTC)
    row = await session.get(
        InstallSettingRow, service_token_scope.SETTING_KEY, populate_existing=True
    )
    if row is not None:
        ids = service_token_scope.stored_connection_ids(row.value)
        if ids is not None and connection_id in ids:
            kept = [i for i in ids if i != connection_id]
            # A new dict, so the JSON column sees the change.
            row.value = {**row.value, "connection_ids": kept}
            row.updated_at = now
            row.updated_by = actor
            _audit(
                session,
                actor=actor,
                repo_id="-",
                label=SCOPE_DROPPED_LABEL,
                result=f"connection {connection_id} removed: the service token no longer lists it "
                f"(now reads {', '.join(kept) or 'no connection'})",
            )
    tokens = (
        (await session.execute(select(AgentTokenRow).where(AgentTokenRow.revoked_at.is_(None))))
        .scalars()
        .all()
    )
    for t in tokens:
        if connection_id not in (t.connection_ids or []):
            continue
        t.connection_ids = [c for c in t.connection_ids if c != connection_id]
        if t.repos is not None:
            # An empty list stays a list: the token then reaches no repository (never "all").
            t.repos = [r for r in t.repos if r.get("connection_id") != connection_id]
        _audit(
            session,
            actor=actor,
            repo_id="-",
            label=TOKEN_DROPPED_LABEL,
            result=f"connection {connection_id} removed: agent token {t.id} ({t.name}) no longer "
            f"lists it (now {', '.join(t.connection_ids) or 'no connection'})",
        )
    log.info("agent_references.connection_dropped", connection_id=connection_id)


async def referenced_ids(session: AsyncSession) -> set[str]:
    """Every connection id a stored service-token scope or any agent token still lists."""
    out: set[str] = set()
    row = await session.get(InstallSettingRow, service_token_scope.SETTING_KEY)
    if row is not None:
        out.update(service_token_scope.stored_connection_ids(row.value) or ())
    token_lists: list[list[str] | None] = list(
        (await session.execute(select(AgentTokenRow.connection_ids))).scalars()
    )
    for ids in token_lists:
        out.update(i for i in (ids or []) if isinstance(i, str))
    return out
