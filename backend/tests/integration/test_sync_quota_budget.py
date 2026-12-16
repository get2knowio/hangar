"""Issue #226 — a cycle's spend is bounded by the provider-reported quota; and issue #222 —
a snapshot names only a revision that was actually evaluated.

With ``HANGAR_SYNC_QUOTA_SHARE`` = s and a reported hourly limit L, a cycle stops before the
next repo once it has spent ``L x s x poll_interval / 3600`` quota-consuming requests (304s
are not charged), or as soon as the provider reports ``L x (1 - s)`` or fewer remaining. The
repos left are deferred to a later cycle — never failed — and fair rotation still applies.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

import hangar.services.sync as sync_mod
from hangar.config import get_settings
from hangar.domain.models import Repo
from hangar.persistence.db import get_sessionmaker
from hangar.providers.base import QuotaState, WebhookEvent, count_not_modified, count_request
from hangar.services.sync import SyncService
from hangar.services.webhooks import apply_event
from tests.integration.sync_fakes import (
    FakeProvider,
    add_live_connection,
    connection_row,
    put_repo,
    repo_row,
)

RESET = datetime.now(UTC) + timedelta(minutes=40)


class QuotaProvider(FakeProvider):
    """A fake that reports a quota and spends ``per_repo`` requests per interrogation, of
    which ``not_modified`` are 304s; ``remaining`` falls by the quota-consuming ones."""

    def __init__(
        self,
        *,
        limit: int = 5000,
        remaining: int = 5000,
        per_repo: int = 100,
        not_modified: int = 0,
    ) -> None:
        super().__init__()
        self.limit = limit
        self.remaining = remaining
        self.per_repo = per_repo
        self.not_modified = not_modified

    def quota(self, connection) -> QuotaState:
        return QuotaState(limit=self.limit, remaining=self.remaining, reset_at=RESET)

    async def interrogate(self, connection, repo_ref, *, previous=None):
        result = await super().interrogate(connection, repo_ref, previous=previous)
        count_request(self.per_repo - 1)  # the base class counted one
        count_not_modified(self.not_modified)
        self.remaining -= self.per_repo - self.not_modified
        return result


@pytest.fixture
def interval(monkeypatch):
    monkeypatch.setattr(get_settings(), "poll_interval_seconds", 300)
    monkeypatch.setattr(get_settings(), "sync_quota_share", 0.8)


def _use(monkeypatch, provider) -> None:
    monkeypatch.setattr(sync_mod, "provider_for", lambda conn: provider)


async def test_a_cycle_stops_at_its_share_of_the_hourly_quota(monkeypatch, interval) -> None:
    # 5000 x 0.8 x 300 / 3600 = 333.3 quota-consuming requests per 5-minute cycle.
    provider = QuotaProvider(per_repo=100)
    _use(monkeypatch, provider)
    provider.set_repos(*[f"r{i}" for i in range(10)])
    cid = await add_live_connection()

    observed = await SyncService(get_sessionmaker()).sync_connection(cid)

    attempt = (await connection_row(cid)).last_attempt
    # Discovery (1) + 4 repos x 100 = 401 >= 333 → the 5th repo is not started.
    assert observed == 4 and attempt["attempted"] == 4 and attempt["deferred"] == 6
    assert attempt["budget_stop"] == "request_budget"
    assert attempt["outcome"] == "ok" and attempt["reason"] is None
    assert attempt["requests"] == 401 and attempt["quota_remaining"] == 4600


async def test_revalidations_are_not_charged_to_the_cycle(monkeypatch, interval) -> None:
    provider = QuotaProvider(per_repo=100, not_modified=90)  # 10 charged per repo
    _use(monkeypatch, provider)
    provider.set_repos(*[f"r{i}" for i in range(10)])
    cid = await add_live_connection()

    assert await SyncService(get_sessionmaker()).sync_connection(cid) == 10

    attempt = (await connection_row(cid)).last_attempt
    assert attempt["budget_stop"] is None
    assert (attempt["requests"], attempt["revalidated"]) == (1001, 900)


async def test_the_reserve_stops_the_cycle_and_waits_for_the_reset(monkeypatch, interval):
    # 5000 x (1 - 0.8) = 1000 left for everything but the poller.
    provider = QuotaProvider(remaining=1000)
    _use(monkeypatch, provider)
    provider.set_repos("a", "b", "c")
    cid = await add_live_connection()
    await put_repo(cid, "a")
    svc = SyncService(get_sessionmaker())

    assert await svc.sync_connection(cid) == 0

    attempt = (await connection_row(cid)).last_attempt
    assert attempt["budget_stop"] == "quota_reserve"
    assert attempt["attempted"] == 0 and attempt["deferred"] == 3
    assert attempt["outcome"] == "ok"  # nothing failed: the repos wait their turn
    assert provider.interrogated == []
    row = await repo_row(cid, "a")
    assert row is not None and row.sync_error is None  # deferred, not marked failed
    # The scheduled poll skips the connection until the quota window resets.
    calls = provider.calls
    await svc.sync_all()
    assert provider.calls == calls
    assert svc._backoff_until[cid] == RESET


@pytest.mark.parametrize(
    ("remaining", "spent", "reset_in", "stop"),
    [
        (1001, 0, 40, None),  # one above the reserve
        (1000, 0, 40, "quota_reserve"),  # 5000 - round(5000 x 0.8): not 999.99...
        (1000, 0, -1, None),  # a report from a window that has reset is not the reserve
        (4000, 333, 40, None),  # 333 < 333.3
        (4000, 334, 40, "request_budget"),
    ],
)
def test_budget_arithmetic(interval, remaining, spent, reset_in, stop) -> None:
    meter = sync_mod.RequestMeter()
    meter.count += spent
    quota = QuotaState(
        limit=5000, remaining=remaining, reset_at=datetime.now(UTC) + timedelta(minutes=reset_in)
    )
    assert sync_mod._budget_stop(meter, quota) == stop


async def test_a_provider_without_a_quota_is_bounded_by_the_repo_budget(monkeypatch, interval):
    provider = FakeProvider()  # reports no quota (like Gitea)
    _use(monkeypatch, provider)
    provider.set_repos(*[f"r{i}" for i in range(4)])
    monkeypatch.setattr(get_settings(), "sync_repos_per_cycle", 3)
    cid = await add_live_connection()

    assert await SyncService(get_sessionmaker()).sync_connection(cid) == 3
    attempt = (await connection_row(cid)).last_attempt
    assert attempt["budget_stop"] is None and attempt["quota_remaining"] is None
    assert attempt["deferred"] == 1


# ------------------------------------------------------------------ revision (#222)
async def test_a_read_without_a_revision_clears_the_old_one(monkeypatch) -> None:
    """The stored revision is the one the LATEST read evaluated — never carried forward."""
    provider = FakeProvider()
    _use(monkeypatch, provider)
    provider.set_repos("api")
    cid = await add_live_connection()
    await put_repo(cid, "api", observed_revision="a" * 40)
    provider.behavior["api"] = lambda previous: Repo(
        id="api", connection_id=cid, evaluated=["description"], observed_revision=None
    )

    await SyncService(get_sessionmaker()).sync_connection(cid)

    row = await repo_row(cid, "api")
    assert row is not None and row.observed_revision is None

    provider.behavior["api"] = lambda previous: Repo(
        id="api", connection_id=cid, evaluated=["description"], observed_revision="b" * 40
    )
    await SyncService(get_sessionmaker()).sync_connection(cid)
    row = await repo_row(cid, "api")
    assert row is not None and row.observed_revision == "b" * 40


POLL = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


async def _apply(cid: str, event: WebhookEvent) -> bool:
    async with get_sessionmaker()() as s:
        return await apply_event(s, event, cid)


async def test_a_ci_delivery_stops_the_snapshot_claiming_its_revision() -> None:
    """A delivery that changes a determination makes the snapshot no longer one read of one
    commit: its revision is withdrawn (and why), until the next full read."""
    cid = await add_live_connection()
    await put_repo(
        cid,
        "api",
        observed_revision="a" * 40,
        ci_status="pass",
        evaluated=["description", "ci_workflow_green"],
        event_state={"watermark": POLL.isoformat(), "ci_at": None, "prs": {}},
    )

    assert await _apply(
        cid, WebhookEvent("api", ci_status="fail", event_at=POLL + timedelta(minutes=5))
    )

    row = await repo_row(cid, "api")
    assert row is not None and row.observed_revision is None
    assert row.event_state["revision_superseded"] is True
    assert row.to_domain().revision_superseded is True


async def test_a_pr_delivery_keeps_the_revision() -> None:
    """PR counts are not determinations: the evaluated revision still stands."""
    cid = await add_live_connection()
    await put_repo(
        cid,
        "api",
        observed_revision="a" * 40,
        open_prs=0,
        event_state={"watermark": POLL.isoformat(), "ci_at": None, "prs": {}},
    )

    assert await _apply(
        cid, WebhookEvent("api", pr_number=3, pr_open=True, event_at=POLL + timedelta(minutes=5))
    )

    row = await repo_row(cid, "api")
    assert row is not None and row.observed_revision == "a" * 40 and row.open_prs == 1
