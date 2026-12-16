"""Freshness and coverage, derived from what the poller recorded (spec 006 FR-003–FR-005).

Pure functions over cached state — no provider calls, no hardcoded values. The overview,
the providers page, repo detail and ``/health`` all derive staleness here, so one rule decides
what "fresh", "stale" and "degraded" mean (Constitution VII, single-sourced).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from hangar.config import get_settings
from hangar.domain.models import ProviderConnection, Repo, SyncOutcome


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def is_stale(dt: datetime | None, *, now: datetime | None = None) -> bool:
    """True when ``dt`` is missing or older than ``stale_after_seconds``."""
    dt = _aware(dt)
    if dt is None:
        return True
    now = now or datetime.now(UTC)
    return (now - dt) > timedelta(seconds=get_settings().stale_after_seconds)


def _iso(dt: datetime | None) -> str | None:
    dt = _aware(dt)
    return dt.isoformat() if dt is not None else None


def repo_state(
    last_observed_at: datetime | None, sync_error: str | None, *, now: datetime | None = None
) -> str:
    """One of ``failing`` | ``never_observed`` | ``stale`` | ``fresh`` (mutually exclusive)."""
    if sync_error:
        return "failing"
    if last_observed_at is None:
        return "never_observed"
    return "stale" if is_stale(last_observed_at, now=now) else "fresh"


def repo_freshness(repo: Repo, *, now: datetime | None = None) -> dict:
    """The ``RepoFreshness`` contract shape for one repo."""
    return {
        "last_observed_at": _iso(repo.last_evaluated_at),
        "last_attempt_at": _iso(repo.last_attempt_at),
        "sync_error": repo.sync_error.value if repo.sync_error is not None else None,
        "stale": repo_state(
            repo.last_evaluated_at, repo.sync_error.value if repo.sync_error else None, now=now
        )
        != "fresh",
    }


def coverage(
    rows: Iterable[tuple[datetime | None, str | None]], *, now: datetime | None = None
) -> dict:
    """``Coverage`` from ``(last_observed_at, sync_error)`` pairs, in one pass."""
    now = now or datetime.now(UTC)
    out = {"repos": 0, "fresh": 0, "stale": 0, "failing": 0, "never_observed": 0}
    for observed_at, error in rows:
        out["repos"] += 1
        out[repo_state(observed_at, error, now=now)] += 1
    return out


def connection_degraded(
    conn: ProviderConnection, cov: dict, *, now: datetime | None = None
) -> bool:
    """Degraded: no recent success, or the latest attempt was not ``ok``, or some cached repo
    is not fresh. A demo fixture is never observed, so only its age can degrade it."""
    if is_stale(conn.last_sync_at, now=now):
        return True
    outcome = (conn.last_attempt or {}).get("outcome")
    if outcome is not None and outcome != SyncOutcome.ok.value:
        return True
    return cov["fresh"] != cov["repos"]


def connection_freshness(
    conn: ProviderConnection, cov: dict, *, now: datetime | None = None
) -> dict:
    """The freshness fields of a connection card."""
    return {
        "last_success_at": _iso(conn.last_sync_at),
        "last_attempt_at": _iso(conn.last_attempt_at),
        "last_attempt": conn.last_attempt,
        "coverage": cov,
        "degraded": connection_degraded(conn, cov, now=now),
    }


def fleet_freshness(
    connections: Iterable[ProviderConnection],
    repos: Iterable[Repo],
    *,
    now: datetime | None = None,
) -> dict:
    """``FleetFreshness`` over the scoped connections and their cached repos.

    ``oldest_success_at`` is the weakest link (null when any connection never succeeded), so
    one fresh connection can never hide a stale one (spec 006 FR-005).
    """
    now = now or datetime.now(UTC)
    conns = list(connections)
    per_conn: dict[str, list[tuple[datetime | None, str | None]]] = {c.id: [] for c in conns}
    all_rows: list[tuple[datetime | None, str | None]] = []
    for r in repos:
        pair = (r.last_evaluated_at, r.sync_error.value if r.sync_error else None)
        all_rows.append(pair)
        per_conn.setdefault(r.connection_id, []).append(pair)
    successes = [_aware(c.last_sync_at) for c in conns]
    attempts = [a for a in (_aware(c.last_attempt_at) for c in conns) if a is not None]
    oldest = (
        None
        if not successes or any(s is None for s in successes)
        else min(s for s in successes if s is not None)
    )
    degraded = sum(
        1 for c in conns if connection_degraded(c, coverage(per_conn[c.id], now=now), now=now)
    )
    return {
        "connections": len(conns),
        "degraded_connections": degraded,
        "oldest_success_at": _iso(oldest),
        "newest_attempt_at": _iso(max(attempts)) if attempts else None,
        "coverage": coverage(all_rows, now=now),
    }
