"""Seed a SQLite database with a ~500-repo fleet for the overview performance proof (spec 006).

Migrates a fresh database with the packaged Alembic migrations, then inserts ``--repos`` repos
spread across ``--connections`` connections with realistic cached snapshots (PRs, CI, alerts,
fails/unknowns, freshness). The connections are flagged as demo fixtures, so the poller never
contacts a provider: the measured browser timing is the cached-read path only, which is the
claim under test (ordinary dashboard reads make no provider calls).

Run with the backend environment (the ``hangar`` package importable)::

    HANGAR_DATABASE_URL=sqlite+aiosqlite:////tmp/hangar-perf.db \\
        python scripts/perf/seed_overview_fleet.py --repos 500 --connections 4
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime, timedelta


async def seed(repos: int, connections: int) -> None:
    from hangar.persistence.db import apply_migrations, get_sessionmaker
    from hangar.persistence.models import ConnectionRow, RepoRow

    await apply_migrations()
    now = datetime.now(UTC)
    async with get_sessionmaker()() as session:
        conn_ids = []
        for c in range(connections):
            cid = f"perf-{c}"
            conn_ids.append(cid)
            session.add(
                ConnectionRow(
                    id=cid,
                    label=f"gh:perf-{c}",
                    provider_type="github",
                    scope="org",
                    auth_mode="fixture",
                    owner=f"perf-{c}",
                    is_demo=True,
                    granted_capabilities=[],
                    last_sync_at=now - timedelta(minutes=c + 1),
                    last_attempt_at=now - timedelta(minutes=c + 1),
                    last_attempt={
                        "trigger": "scheduled",
                        "outcome": "ok",
                        "reason": None,
                        "listing_complete": True,
                        "listed": 0,
                        "attempted": 0,
                        "observed": 0,
                        "failed": 0,
                        "deferred": 0,
                        "pruned": 0,
                        "renamed": 0,
                        "requests": 0,
                        "retry_after_seconds": None,
                    },
                )
            )
        await session.flush()
        for i in range(repos):
            stale = i % 25 == 0
            session.add(
                RepoRow(
                    id=f"repo-{i:04d}",
                    connection_id=conn_ids[i % connections],
                    description=f"Service {i} of the performance fleet",
                    default_branch="main",
                    open_prs=i % 6,
                    bot_prs=i % 3 if i % 6 else 0,
                    ci_status="fail" if i % 9 == 0 else "pass",
                    alerts={
                        "critical": int(i % 17 == 0),
                        "high": i % 4,
                        "moderate": i % 3,
                        "low": 0,
                    },
                    release_pending_days=(i % 40) if i % 3 == 0 else None,
                    fails=["license", "cooldown"]
                    if i % 2
                    else ["cooldown"]
                    if i % 5
                    else [],
                    unknowns=["two_fa"] if i % 4 == 0 else [],
                    evaluated=None,
                    last_evaluated_at=now
                    - (timedelta(days=3) if stale else timedelta(minutes=5)),
                    last_attempt_at=now - timedelta(minutes=5),
                    sync_error="error" if i % 50 == 7 else None,
                    pull_requests=[],
                )
            )
        await session.commit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repos", type=int, default=500)
    parser.add_argument("--connections", type=int, default=4)
    args = parser.parse_args(argv)
    if not os.environ.get("HANGAR_DATABASE_URL", "").startswith("sqlite"):
        print("set HANGAR_DATABASE_URL to a fresh SQLite database", file=sys.stderr)
        return 2
    asyncio.run(seed(args.repos, args.connections))
    print(f"seeded {args.repos} repos across {args.connections} connections")
    return 0


if __name__ == "__main__":
    sys.exit(main())
