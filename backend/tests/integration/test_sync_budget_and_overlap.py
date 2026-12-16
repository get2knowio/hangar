"""Spec 006 US4 — fair progress past the per-cycle budget, quota exhaustion, bounded retries
and overlapping refreshes.

Regressions covered: the per-cycle budget used to take the first 500 refs every time (repos
past it were never observed); a rate-limited 403 used to be mapped to "forbidden" and
recorded as a permission unknown over the last good snapshot; githubkit's default retry
could sleep up to an hour inside a cycle; overlapping triggers ran parallel provider passes.
"""

from __future__ import annotations

import asyncio
import math
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
import respx

import hangar.services.sync as sync_mod
from hangar.config import get_settings
from hangar.domain.models import Capability, ProviderConnection
from hangar.persistence.db import get_sessionmaker
from hangar.providers.base import ProviderRateLimited
from hangar.providers.github.adapter import GitHubAdapter, _BoundedRateLimitRetry
from hangar.services.sync import SyncService
from tests.integration.sync_fakes import (
    FakeProvider,
    add_live_connection,
    connection_row,
    put_repo,
    repo_row,
)

API = "https://api.github.com"


@pytest.fixture
def fake(monkeypatch) -> FakeProvider:
    provider = FakeProvider()
    monkeypatch.setattr(sync_mod, "provider_for", lambda conn: provider)
    return provider


# ------------------------------------------------------------------- fair progress
async def test_every_repo_is_observed_within_ceil_n_over_budget_cycles(fake, monkeypatch):
    monkeypatch.setattr(get_settings(), "sync_repos_per_cycle", 5)
    cid = await add_live_connection()
    names = [f"r{i:02d}" for i in range(12)]
    fake.set_repos(*names)
    svc = SyncService(get_sessionmaker())

    for _ in range(math.ceil(len(names) / 5)):
        await svc.sync_connection(cid)

    # The first 12 observations are 12 different repos: none starved, none observed twice
    # before every other one was observed once. The last cycle's spare budget then goes to
    # the least recently observed (r00, r01, r02).
    assert sorted(fake.interrogated[:12]) == names
    assert fake.interrogated[12:] == ["r00", "r01", "r02"]
    attempt = (await connection_row(cid)).last_attempt
    assert attempt["deferred"] == 7 and attempt["listed"] == 12


async def test_new_repos_are_observed_before_previously_observed_ones(fake, monkeypatch):
    monkeypatch.setattr(get_settings(), "sync_repos_per_cycle", 1)
    cid = await add_live_connection()
    old = datetime.now(UTC) - timedelta(hours=1)
    for name in ("a", "b"):
        await put_repo(cid, name, last_attempt_at=old)
    fake.set_repos("a", "b", "zz-new")

    await SyncService(get_sessionmaker()).sync_connection(cid)

    assert fake.interrogated == ["zz-new"]


async def test_least_recently_attempted_goes_next(fake, monkeypatch):
    monkeypatch.setattr(get_settings(), "sync_repos_per_cycle", 1)
    cid = await add_live_connection()
    now = datetime.now(UTC)
    await put_repo(cid, "recent", last_attempt_at=now - timedelta(minutes=1))
    await put_repo(cid, "oldest", last_attempt_at=now - timedelta(days=2))
    fake.set_repos("recent", "oldest")

    await SyncService(get_sessionmaker()).sync_connection(cid)

    assert fake.interrogated == ["oldest"]


# ---------------------------------------------------------------- quota exhaustion
async def test_rate_limit_mid_cycle_stops_the_cycle_and_keeps_snapshots(fake) -> None:
    cid = await add_live_connection()
    for name in ("a", "b", "c"):
        await put_repo(cid, name)
    fake.set_repos("a", "b", "c")
    fake.behavior["b"] = "rate_limit"
    svc = SyncService(get_sessionmaker())

    await svc.sync_connection(cid)

    assert fake.interrogated == ["a", "b"]  # nothing after the quota ran out
    attempt = (await connection_row(cid)).last_attempt
    assert (attempt["outcome"], attempt["reason"]) == ("partial", "rate_limited")
    assert attempt["retry_after_seconds"] == 1800
    b = await repo_row(cid, "b")
    c = await repo_row(cid, "c")
    assert b is not None and b.sync_error == "rate_limited" and b.description == "cached b"
    assert b.unknowns == []  # never recorded as a permission unknown
    assert c is not None and c.description == "cached c" and c.sync_error is None
    # The connection backs off at least until the provider's reset.
    until = svc._backoff_until[cid]
    assert until - datetime.now(UTC) >= timedelta(seconds=1700)

    # A scheduled pass inside the window makes no provider call.
    calls = fake.calls
    await svc.sync_all()
    assert fake.calls == calls


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_rate_limited_resource_is_not_recorded_as_forbidden(respx_mock) -> None:
    conn = ProviderConnection(
        id="gh-pat",
        label="gh:acme",
        provider_type="github",
        scope="org",
        auth_mode="PAT",
        granted_capabilities={Capability.read_files},
        has_credential=True,
        token="ghp_pat",
    )
    respx_mock.get(f"{API}/repos/acme/hangar").mock(
        return_value=httpx.Response(
            403,
            headers={
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(int(datetime.now(UTC).timestamp()) + 3600),
            },
            json={"message": "API rate limit exceeded"},
        )
    )
    respx_mock.route().mock(return_value=httpx.Response(404, json={}))

    with pytest.raises(ProviderRateLimited) as exc:
        await GitHubAdapter().interrogate(conn, "hangar")

    assert exc.value.retry_after_seconds is not None and exc.value.retry_after_seconds > 3000
    # Bounded retries: an hour-long wait is never slept inside a cycle — one request only.
    assert len(respx_mock.calls) == 1


def _limited(seconds: float):
    from githubkit.exception import PrimaryRateLimitExceeded

    exc = PrimaryRateLimitExceeded.__new__(PrimaryRateLimitExceeded)
    exc.retry_after = timedelta(seconds=seconds)
    return exc


@pytest.mark.parametrize(
    ("wait", "attempt", "retry"),
    [(5, 0, True), (60, 1, True), (61, 0, False), (5, 2, False), (3600, 0, False)],
)
def test_rate_limit_retry_is_bounded(wait, attempt, retry) -> None:
    decision = _BoundedRateLimitRetry(max_retry=2, max_wait_seconds=60)
    assert decision(_limited(wait), attempt).do_retry is retry


def test_non_rate_limit_errors_are_not_retried_by_the_rate_limit_rule() -> None:
    decision = _BoundedRateLimitRetry(max_retry=2, max_wait_seconds=60)
    assert decision(SimpleNamespace(), 0).do_retry is False  # type: ignore[arg-type]


# --------------------------------------------------------------- overlapping refreshes
async def test_overlapping_triggers_make_one_provider_pass(fake) -> None:
    cid = await add_live_connection()
    fake.set_repos("a", "b")
    gate = asyncio.Event()

    async def slow(_ref: str) -> None:
        await gate.wait()

    fake.on_interrogate = slow
    svc = SyncService(get_sessionmaker())

    first = asyncio.create_task(svc.sync_connection(cid, trigger="scheduled"))
    await asyncio.sleep(0.05)
    assert svc.is_syncing(cid)
    second = await svc.sync_connection(cid, trigger="manual")  # coalesced, returns at once
    gate.set()
    assert await first == 2 and second == 0
    assert fake.interrogated == ["a", "b"]  # one pass, not two
    assert fake.calls == 3  # one discovery + two interrogations
    assert (await connection_row(cid)).last_attempt["trigger"] == "scheduled"


async def test_different_connections_sync_concurrently(fake) -> None:
    a = await add_live_connection("gh:a", "a")
    b = await add_live_connection("gh:b", "b")
    fake.set_repos("x")
    svc = SyncService(get_sessionmaker())
    results = await asyncio.gather(svc.sync_connection(a), svc.sync_connection(b))
    assert results == [1, 1]


def test_default_per_cycle_cap_fits_a_single_operator_fleet() -> None:
    """The default cap is sized for a typical fleet (one steady-state cycle refreshes up to
    100 repos per connection), not the 500-repo sizing target; larger fleets raise it."""
    from hangar.config import Settings

    assert Settings.model_fields["sync_repos_per_cycle"].default == 100
