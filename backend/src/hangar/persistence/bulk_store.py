"""Durable bulk-remediation history: runs and their per-target rows (spec 011).

Every count shown for a run is computed here from ``bulk_targets`` on each read (one grouped
query), never stored or kept in memory — so what the operator sees after a restart, or after a
connection is removed, is exactly the recorded history (FR-010).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.domain.models import BulkRunStatus, BulkTargetState
from hangar.persistence.models import BulkRunRow, BulkTargetRow

TERMINAL_TARGET_STATES = frozenset(
    {
        BulkTargetState.excluded.value,
        BulkTargetState.succeeded.value,
        BulkTargetState.skipped.value,
        BulkTargetState.failed.value,
        BulkTargetState.cancelled.value,
    }
)


def _now() -> datetime:
    return datetime.now(UTC)


def aware(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes for timezone-aware columns; read them as UTC."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


async def add_run(session: AsyncSession, run: BulkRunRow, targets: Iterable[BulkTargetRow]) -> None:
    session.add(run)
    session.add_all(list(targets))
    await session.commit()


async def get_run(session: AsyncSession, run_id: str) -> BulkRunRow | None:
    # ``populate_existing``: the statements below update rows without the identity map, so a
    # cached object would otherwise be read stale.
    return await session.get(BulkRunRow, run_id, populate_existing=True)


async def list_runs(session: AsyncSession, limit: int = 20) -> list[BulkRunRow]:
    stmt = select(BulkRunRow).order_by(BulkRunRow.created_at.desc()).limit(limit)
    return list((await session.execute(stmt)).scalars().all())


async def list_targets(session: AsyncSession, run_id: str) -> list[BulkTargetRow]:
    stmt = select(BulkTargetRow).where(BulkTargetRow.run_id == run_id).order_by(BulkTargetRow.seq)
    return list((await session.execute(stmt)).scalars().all())


async def get_target(session: AsyncSession, run_id: str, seq: int) -> BulkTargetRow | None:
    return await session.get(BulkTargetRow, {"run_id": run_id, "seq": seq}, populate_existing=True)


async def counts(
    session: AsyncSession, run_ids: list[str]
) -> dict[str, tuple[dict[str, int], dict[str, int]]]:
    """``run_id -> (per-state counts, per-outcome counts)``, computed from the target rows."""
    out: dict[str, tuple[dict[str, int], dict[str, int]]] = {
        rid: ({s.value: 0 for s in BulkTargetState}, {}) for rid in run_ids
    }
    if not run_ids:
        return out
    by_state = await session.execute(
        select(BulkTargetRow.run_id, BulkTargetRow.state, func.count())
        .where(BulkTargetRow.run_id.in_(run_ids))
        .group_by(BulkTargetRow.run_id, BulkTargetRow.state)
    )
    for run_id, state, n in by_state.all():
        out[run_id][0][state] = int(n)
    by_outcome = await session.execute(
        select(BulkTargetRow.run_id, BulkTargetRow.outcome, func.count())
        .where(BulkTargetRow.run_id.in_(run_ids), BulkTargetRow.outcome.is_not(None))
        .group_by(BulkTargetRow.run_id, BulkTargetRow.outcome)
    )
    for run_id, outcome, n in by_outcome.all():
        out[run_id][1][str(outcome)] = int(n)
    return out


async def set_run(session: AsyncSession, run_id: str, **values: Any) -> None:
    values.setdefault("updated_at", _now())
    await session.execute(update(BulkRunRow).where(BulkRunRow.id == run_id).values(**values))
    await session.commit()


async def transition_run(
    session: AsyncSession, run_id: str, *, from_: Iterable[str], **values: Any
) -> bool:
    """Compare-and-set the run's status: True only when it was in ``from_`` (race-safe)."""
    values.setdefault("updated_at", _now())
    result = await session.execute(
        update(BulkRunRow)
        .where(BulkRunRow.id == run_id, BulkRunRow.status.in_(list(from_)))
        .values(**values)
    )
    await session.commit()
    return (result.rowcount or 0) == 1  # type: ignore[attr-defined]


async def claim_target(session: AsyncSession, run_id: str, seq: int, actor: str) -> bool:
    """Move one target ``pending → running`` (compare-and-set), counting the attempt."""
    result = await session.execute(
        update(BulkTargetRow)
        .where(
            BulkTargetRow.run_id == run_id,
            BulkTargetRow.seq == seq,
            BulkTargetRow.state == BulkTargetState.pending.value,
        )
        .values(
            state=BulkTargetState.running.value,
            attempts=BulkTargetRow.attempts + 1,
            actor=actor,
            started_at=_now(),
            finished_at=None,
        )
    )
    await session.commit()
    return (result.rowcount or 0) == 1  # type: ignore[attr-defined]


async def finish_target(
    session: AsyncSession, run_id: str, seq: int, *, state: BulkTargetState, **values: Any
) -> None:
    await session.execute(
        update(BulkTargetRow)
        .where(BulkTargetRow.run_id == run_id, BulkTargetRow.seq == seq)
        .values(state=state.value, finished_at=_now(), **values)
    )
    await session.commit()


async def requeue(
    session: AsyncSession, run_id: str, *, from_state: BulkTargetState, outcome: str | None = None
) -> int:
    """Move every target in ``from_state`` back to ``pending``; returns how many moved."""
    values: dict[str, Any] = {"state": BulkTargetState.pending.value}
    if outcome is not None:
        values["outcome"] = outcome
    result = await session.execute(
        update(BulkTargetRow)
        .where(BulkTargetRow.run_id == run_id, BulkTargetRow.state == from_state.value)
        .values(**values)
    )
    await session.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def cancel_pending(session: AsyncSession, run_id: str) -> int:
    result = await session.execute(
        update(BulkTargetRow)
        .where(
            BulkTargetRow.run_id == run_id,
            BulkTargetRow.state == BulkTargetState.pending.value,
        )
        .values(state=BulkTargetState.cancelled.value, outcome="cancelled", finished_at=_now())
    )
    await session.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def has_state(session: AsyncSession, run_id: str, state: BulkTargetState) -> bool:
    found = await session.execute(
        select(BulkTargetRow.seq)
        .where(BulkTargetRow.run_id == run_id, BulkTargetRow.state == state.value)
        .limit(1)
    )
    return found.first() is not None


async def active_runs(session: AsyncSession) -> list[BulkRunRow]:
    stmt = select(BulkRunRow).where(
        BulkRunRow.status.in_([BulkRunStatus.running.value, BulkRunStatus.cancelling.value])
    )
    return list((await session.execute(stmt)).scalars().all())


async def mark_running_failed(session: AsyncSession, run_id: str, outcome: str) -> int:
    """A target left ``running`` by a vanished process: its result is unknown → retryable."""
    result = await session.execute(
        update(BulkTargetRow)
        .where(
            BulkTargetRow.run_id == run_id,
            BulkTargetRow.state == BulkTargetState.running.value,
        )
        .values(state=BulkTargetState.failed.value, outcome=outcome, finished_at=_now())
    )
    await session.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def defer_target(
    session: AsyncSession,
    run_id: str,
    seq: int,
    outcome: str,
    detail: str = "deferred: not attempted; retry once the provider's quota allows",
) -> bool:
    """Record a pending target as deferred (failed, retryable) WITHOUT attempting it."""
    result = await session.execute(
        update(BulkTargetRow)
        .where(
            BulkTargetRow.run_id == run_id,
            BulkTargetRow.seq == seq,
            BulkTargetRow.state == BulkTargetState.pending.value,
        )
        .values(
            state=BulkTargetState.failed.value,
            outcome=outcome,
            detail=detail,
            finished_at=_now(),
        )
    )
    await session.commit()
    return (result.rowcount or 0) == 1  # type: ignore[attr-defined]
