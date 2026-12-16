"""Spec 006 US1 — staleness is visible and never hidden.

Drives the production ``SyncService`` against a scripted provider and the real database:
every attempt is recorded separately from the last success, ``last_sync_at`` advances only
on an ``ok`` attempt (regression: it used to advance even when every repo failed), the last
good snapshot survives every failure, and coverage counts fresh / stale / failing repos.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

import hangar.services.sync as sync_mod
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import ConnectionRow
from hangar.providers.base import ProviderRateLimited
from hangar.services.freshness import coverage, fleet_freshness
from hangar.services.sync import SyncService, format_relative
from tests.integration.sync_fakes import (
    FakeProvider,
    add_live_connection,
    connection_row,
    put_repo,
    repo_row,
)

OLD = datetime(2026, 1, 1, tzinfo=UTC)


def _utc(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


@pytest.fixture
def fake(monkeypatch) -> FakeProvider:
    provider = FakeProvider()
    monkeypatch.setattr(sync_mod, "provider_for", lambda conn: provider)
    return provider


async def _set_last_sync(cid: str, when: datetime | None) -> None:
    async with get_sessionmaker()() as s:
        row = await s.get(ConnectionRow, cid)
        assert row is not None
        row.last_sync_at = when
        await s.commit()


async def test_discovery_failure_keeps_snapshots_and_records_a_failed_attempt(fake) -> None:
    cid = await add_live_connection()
    await put_repo(cid, "api")
    await _set_last_sync(cid, OLD)
    fake.discover_error = RuntimeError("provider down")
    svc = SyncService(get_sessionmaker())

    assert await svc.sync_connection(cid) == 0

    row = await repo_row(cid, "api")
    assert row is not None and row.description == "cached api"  # last good snapshot served
    conn = await connection_row(cid)
    assert conn.last_sync_at is not None and conn.last_sync_at.replace(tzinfo=UTC) == OLD
    assert conn.last_attempt_at is not None
    assert conn.last_attempt["outcome"] == "failed"
    assert conn.last_attempt["reason"] == "provider_error"
    assert conn.last_attempt["trigger"] == "manual"
    assert cid in svc._backoff_until  # backs off instead of hammering the provider


async def test_quota_exhausted_at_discovery_backs_off_until_the_reset(fake) -> None:
    cid = await add_live_connection()
    await put_repo(cid, "api")
    fake.discover_error = ProviderRateLimited("quota", retry_after_seconds=2400)
    svc = SyncService(get_sessionmaker())

    await svc.sync_connection(cid)

    conn = await connection_row(cid)
    assert conn.last_attempt["outcome"] == "failed"
    assert conn.last_attempt["reason"] == "rate_limited"
    assert conn.last_attempt["retry_after_seconds"] == 2400
    assert conn.last_sync_at is None
    # The provider's reset (40 min) beats the 60 s exponential start.
    wait = (svc._backoff_until[cid] - datetime.now(UTC)).total_seconds()
    assert 2300 < wait <= 2400
    assert (await repo_row(cid, "api")).description == "cached api"  # type: ignore[union-attr]


async def test_unreadable_credential_is_a_failed_attempt_with_no_provider_call(
    fake, monkeypatch
) -> None:
    cid = await add_live_connection()
    async with get_sessionmaker()() as s:
        row = await s.get(ConnectionRow, cid)
        assert row is not None
        row.credential_ciphertext = None  # live connection, credential gone
        await s.commit()
    # provider_for is the real one here: it must refuse before any provider exists.
    import hangar.providers.registry as registry

    monkeypatch.setattr(sync_mod, "provider_for", registry.provider_for)

    assert await SyncService(get_sessionmaker()).sync_connection(cid) == 0
    conn = await connection_row(cid)
    assert conn.last_attempt["outcome"] == "failed"
    assert conn.last_attempt["reason"] == "credential_unavailable"
    assert conn.last_attempt["requests"] == 0
    assert fake.calls == 0


async def test_one_bad_repo_among_healthy_ones_is_partial_and_isolated(fake) -> None:
    cid = await add_live_connection()
    for name in ("a", "b", "c"):
        await put_repo(cid, name)
    await _set_last_sync(cid, OLD)
    fake.set_repos("a", "b", "c")
    fake.behavior["b"] = "error"

    assert await SyncService(get_sessionmaker()).sync_connection(cid) == 2

    assert (await repo_row(cid, "a")).description == "fresh a"  # type: ignore[union-attr]
    assert (await repo_row(cid, "c")).description == "fresh c"  # type: ignore[union-attr]
    bad = await repo_row(cid, "b")
    assert bad is not None and bad.description == "cached b"
    assert bad.sync_error == "error" and bad.last_attempt_at is not None
    assert bad.last_evaluated_at.replace(tzinfo=UTC) == OLD  # its observation did not move
    conn = await connection_row(cid)
    a = conn.last_attempt
    assert (a["outcome"], a["reason"]) == ("partial", "repo_errors")
    assert (a["attempted"], a["observed"], a["failed"], a["deferred"]) == (3, 2, 1, 0)
    assert conn.last_sync_at.replace(tzinfo=UTC) == OLD  # no success claimed


async def test_every_repo_failing_does_not_advance_last_sync_regression(fake) -> None:
    # R1: last_sync_at used to be stamped after the loop even when every repo raised.
    cid = await add_live_connection()
    await put_repo(cid, "a")
    await put_repo(cid, "b")
    fake.set_repos("a", "b")
    fake.behavior.update(a="error", b="error")

    await SyncService(get_sessionmaker()).sync_connection(cid)

    conn = await connection_row(cid)
    assert conn.last_sync_at is None
    assert conn.last_attempt["outcome"] == "failed"
    assert conn.last_attempt["reason"] == "repo_errors"


async def test_listed_but_unreadable_repo_is_kept_as_inaccessible(fake) -> None:
    cid = await add_live_connection()
    await put_repo(cid, "ghost")
    fake.set_repos("ghost")
    fake.behavior["ghost"] = "none"  # interrogate → None: its own resource is 404/403

    await SyncService(get_sessionmaker()).sync_connection(cid)

    row = await repo_row(cid, "ghost")
    assert row is not None and row.sync_error == "inaccessible"
    assert (await connection_row(cid)).last_attempt["outcome"] == "failed"


async def test_ok_attempt_advances_last_success_and_clears_errors(fake) -> None:
    cid = await add_live_connection()
    await put_repo(cid, "a", sync_error="error")
    fake.set_repos("a")
    before = datetime.now(UTC)

    assert await SyncService(get_sessionmaker()).sync_connection(cid, trigger="scheduled") == 1

    conn = await connection_row(cid)
    assert conn.last_attempt["outcome"] == "ok" and conn.last_attempt["reason"] is None
    assert conn.last_attempt["trigger"] == "scheduled"
    assert conn.last_sync_at.replace(tzinfo=UTC) >= before
    assert conn.last_attempt_at.replace(tzinfo=UTC) >= before
    row = await repo_row(cid, "a")
    assert row is not None and row.sync_error is None
    assert row.last_evaluated_at.replace(tzinfo=UTC) >= before


async def test_unchanged_304_style_observation_counts_as_fresh(fake) -> None:
    # An adapter that revalidates (304) returns the carried-forward snapshot: that is a
    # successful observation, unlike a failure (FR-006).
    cid = await add_live_connection()
    await put_repo(cid, "a", sync_error="inaccessible")
    fake.set_repos("a")
    fake.behavior["a"] = lambda previous: previous  # unchanged: the cached snapshot itself

    await SyncService(get_sessionmaker()).sync_connection(cid)

    row = await repo_row(cid, "a")
    assert row is not None and row.description == "cached a" and row.sync_error is None
    assert row.last_evaluated_at.replace(tzinfo=UTC) > OLD
    assert (await connection_row(cid)).last_attempt["outcome"] == "ok"


def test_coverage_splits_fresh_stale_failing_and_never_observed() -> None:
    now = datetime.now(UTC)
    cov = coverage(
        [
            (now - timedelta(seconds=10), None),  # fresh
            (now - timedelta(days=2), None),  # stale
            (now, "error"),  # failing (error wins over recency)
            (None, None),  # never observed
            (None, "inaccessible"),  # failing
        ],
        now=now,
    )
    assert cov == {"repos": 5, "fresh": 1, "stale": 1, "failing": 2, "never_observed": 1}


def test_fleet_freshness_reports_the_oldest_success_and_degraded_connections() -> None:
    from hangar.domain.models import ProviderConnection, Repo

    now = datetime.now(UTC)

    def conn(cid: str, success: datetime | None, outcome: str = "ok") -> ProviderConnection:
        return ProviderConnection(
            id=cid,
            label=f"gh:{cid}",
            provider_type="github",
            scope="org",
            auth_mode="x",
            last_sync_at=success,
            last_attempt_at=now,
            last_attempt={"outcome": outcome},
        )

    conns = [
        conn("fresh", now),
        conn("old", now - timedelta(hours=3)),
        conn("part", now, "partial"),
    ]
    repos = [Repo(id="r", connection_id="fresh", last_evaluated_at=now)]
    ff = fleet_freshness(conns, repos, now=now)
    assert ff["connections"] == 3
    assert ff["degraded_connections"] == 2  # the stale one and the partial one
    assert ff["oldest_success_at"] == (now - timedelta(hours=3)).isoformat()
    # Any connection that never succeeded makes the fleet's oldest success "never".
    assert fleet_freshness([*conns, conn("new", None)], repos, now=now)["oldest_success_at"] is None


def test_overview_providers_and_health_expose_freshness_separately(client) -> None:
    providers = client.get("/api/v1/providers").json()["connections"]
    assert providers
    for card in providers:
        for key in ("last_success_at", "last_attempt_at", "last_attempt", "coverage", "degraded"):
            assert key in card
        assert _utc(card["last_success_at"]) == _utc(card["last_sync_at"])
        cov = card["coverage"]
        assert cov["fresh"] + cov["stale"] + cov["failing"] + cov["never_observed"] == cov["repos"]

    ov = client.get("/api/v1/fleet/overview").json()
    fresh = ov["summary"]["freshness"]
    assert fresh["connections"] == len(providers)
    assert fresh["coverage"]["repos"] == ov["summary"]["repo_count"]
    assert fresh["degraded_connections"] == sum(1 for c in providers if c["degraded"])
    # Fleet "synced" is the OLDEST success, never the newest (regression: max() hid stale ones).
    oldest = min(_utc(c["last_sync_at"]) for c in providers)
    assert ov["summary"]["synced"] == format_relative(oldest)
    assert all("freshness" in r for r in ov["repos"])

    health = client.get("/api/v1/health").json()
    for c in health["connections"]:
        assert "last_attempt_at" in c and "last_outcome" in c

    row = ov["repos"][0]
    detail = client.get(f"/api/v1/repos/{row['connection_id']}/{row['id']}").json()
    assert set(detail["freshness"]) == {
        "last_observed_at",
        "last_attempt_at",
        "sync_error",
        "stale",
    }
