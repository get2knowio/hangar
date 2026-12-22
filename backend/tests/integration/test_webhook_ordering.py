"""Spec 006 US3 — signed webhook deliveries are duplicate- and order-safe.

Service level: ``apply_event`` against real rows (regression: the old ``pr_delta`` counter
double-counted duplicates, went negative on closed-before-opened and never changed
``bot_prs``). HTTP level: the signed receiver resolves the repo by the URL's connection, so
a delivery signed for another connection is refused and a same-named repo elsewhere is never
touched; a missed delivery is reconciled by the next poll.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta

import pytest

import hangar.services.sync as sync_mod
from hangar.domain.models import PrMark, Repo
from hangar.persistence.db import get_sessionmaker
from hangar.providers.base import WebhookEvent, WebhookPullRequest
from hangar.services.sync import SyncService
from hangar.services.webhooks import apply_event
from tests.integration.sync_fakes import (
    FakeProvider,
    add_live_connection,
    put_repo,
    repo_row,
)

POLL = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def _t(minutes: int) -> datetime:
    return POLL + timedelta(minutes=minutes)


def _baseline(prs: dict[int, tuple[bool, bool, int]] | None = None, **extra) -> dict:
    """An event_state as a poll at POLL would write it: pr -> (open, bot, minutes)."""
    marks = {
        str(n): {"open": o, "bot": b, "at": _t(m).isoformat()}
        for n, (o, b, m) in (prs or {}).items()
    }
    return {"watermark": POLL.isoformat(), "ci_at": None, "prs": marks, **extra}


def _pr(number: int, *, open_: bool, at: datetime | None, bot: bool = False) -> WebhookEvent:
    return WebhookEvent(
        "api",
        pr_number=number,
        pr_open=open_,
        pr_is_bot=bot,
        event_at=at,
        pr=WebhookPullRequest(
            number=number,
            title=f"PR {number}",
            url=None,
            kind="bot" if bot else "human",
            created_at=_t(-60).isoformat(),
            draft=False,
        ),
    )


async def _seed(cid: str, **fields) -> None:
    fields.setdefault("event_state", _baseline())
    fields.setdefault("open_prs", 0)
    fields.setdefault("bot_prs", 0)
    await put_repo(cid, "api", **fields)


async def _apply(cid: str, event: WebhookEvent) -> bool:
    async with get_sessionmaker()() as s:
        return await apply_event(s, event, cid)


async def _counts(cid: str) -> tuple[int, int]:
    row = await repo_row(cid, "api")
    assert row is not None
    return row.open_prs, row.bot_prs


# ---------------------------------------------------------------------- PR ordering
async def test_duplicate_delivery_counts_once() -> None:
    cid = await add_live_connection()
    await _seed(cid)
    opened = _pr(7, open_=True, at=_t(5))
    assert await _apply(cid, opened) is True
    assert await _apply(cid, opened) is False  # redelivery
    assert await _counts(cid) == (1, 0)


async def test_closed_delivered_before_opened_never_goes_negative() -> None:
    cid = await add_live_connection()
    await _seed(cid)
    assert await _apply(cid, _pr(7, open_=False, at=_t(10))) is True
    assert await _apply(cid, _pr(7, open_=True, at=_t(5))) is False  # older: ignored
    assert await _counts(cid) == (0, 0)


async def test_bot_counts_follow_open_and_close() -> None:
    cid = await add_live_connection()
    await _seed(cid, event_state=_baseline({1: (True, False, -30)}), open_prs=1)
    await _apply(cid, _pr(2, open_=True, at=_t(1), bot=True))
    await _apply(cid, _pr(3, open_=True, at=_t(2), bot=True))
    assert await _counts(cid) == (3, 2)
    await _apply(cid, _pr(2, open_=False, at=_t(3), bot=True))
    assert await _counts(cid) == (2, 1)


async def test_delivery_older_than_the_last_poll_is_ignored() -> None:
    # The poll already saw PR 9 open; a close stamped before the poll began is stale.
    cid = await add_live_connection()
    await _seed(cid, event_state=_baseline({9: (True, False, -20)}), open_prs=1)
    assert await _apply(cid, _pr(9, open_=False, at=_t(-10))) is False
    assert await _counts(cid) == (1, 0)


async def test_delivery_with_no_timestamp_is_not_applied() -> None:
    cid = await add_live_connection()
    await _seed(cid)
    assert await _apply(cid, _pr(7, open_=True, at=None)) is False
    assert await _counts(cid) == (0, 0)


async def test_legacy_row_without_a_poll_baseline_is_not_applied() -> None:
    cid = await add_live_connection()
    await _seed(cid, event_state=None, open_prs=4)
    assert await _apply(cid, _pr(7, open_=True, at=_t(5))) is False
    assert await _counts(cid) == (4, 0)  # untouched until a poll writes a baseline


async def test_unknown_pr_set_keeps_counts_until_the_next_poll() -> None:
    # A poll that could not list every open PR stores prs=None: counts stay the poll's.
    cid = await add_live_connection()
    await _seed(
        cid, event_state={"watermark": POLL.isoformat(), "ci_at": None, "prs": None}, open_prs=30
    )
    assert await _apply(cid, _pr(7, open_=True, at=_t(5))) is False
    assert await _counts(cid) == (30, 0)


async def test_unknown_repo_is_ignored() -> None:
    cid = await add_live_connection()
    assert await _apply(cid, _pr(7, open_=True, at=_t(5))) is False


# ---------------------------------------------------------------------- CI ordering
async def test_ci_out_of_order_keeps_the_newest_and_updates_the_determination() -> None:
    cid = await add_live_connection()
    await _seed(cid, ci_status="pass", evaluated=["description", "ci_workflow_green"])
    fail = WebhookEvent("api", ci_status="fail", event_at=_t(10))
    older_pass = WebhookEvent("api", ci_status="pass", event_at=_t(5))
    assert await _apply(cid, fail) is True
    assert await _apply(cid, older_pass) is False
    row = await repo_row(cid, "api")
    assert row is not None and row.ci_status == "fail"
    assert "ci_workflow_green" in row.fails  # the check agrees with the status it shows
    assert await _apply(cid, WebhookEvent("api", ci_status="pass", event_at=_t(15))) is True
    row = await repo_row(cid, "api")
    assert row is not None and "ci_workflow_green" not in row.fails


async def test_a_delivered_run_drops_the_no_ci_configured_evidence() -> None:
    """#275: a poll that found no CI records why the check fails; a delivered run disproves
    it, so its evidence must not outlive the determination it explained."""
    cid = await add_live_connection()
    await _seed(
        cid,
        ci_status="none",
        fails=["ci_workflow_green"],
        evaluated=["description", "ci_workflow_green"],
        check_details={
            "ci_workflow_green": "No workflows in .github/workflows",
            "readme_badges": "kept",
        },
    )
    assert await _apply(cid, WebhookEvent("api", ci_status="pass", event_at=_t(1))) is True
    row = await repo_row(cid, "api")
    assert row is not None and "ci_workflow_green" not in row.fails
    assert row.check_details == {"readme_badges": "kept"}


async def test_ci_determination_is_not_invented_when_never_evaluated() -> None:
    cid = await add_live_connection()
    await _seed(cid, ci_status="none", evaluated=["description"])
    await _apply(cid, WebhookEvent("api", ci_status="fail", event_at=_t(1)))
    row = await repo_row(cid, "api")
    assert row is not None and row.ci_status == "fail" and "ci_workflow_green" not in row.fails


# ------------------------------------------------------------- eventual agreement
async def test_missed_delivery_is_reconciled_by_the_next_poll(monkeypatch) -> None:
    """Deliveries for PRs 7 (opened) and 8 (bot, opened) were lost. The next poll replaces
    the counts with the provider's answer and re-baselines, so a late redelivery of an event
    the poll already reflects changes nothing."""
    cid = await add_live_connection()
    await _seed(cid)
    fake = FakeProvider()
    fake.set_repos("api")
    now = datetime.now(UTC)  # the poll's watermark is the real time its read started
    opened_7, opened_8 = now - timedelta(minutes=10), now - timedelta(minutes=9)

    def provider_truth(previous: Repo | None) -> Repo:
        return Repo(
            id="api",
            connection_id=cid,
            open_prs=2,
            bot_prs=1,
            evaluated=[],
            pr_marks={
                "7": PrMark(open=True, bot=False, at=opened_7),
                "8": PrMark(open=True, bot=True, at=opened_8),
            },
        )

    fake.behavior["api"] = provider_truth
    monkeypatch.setattr(sync_mod, "provider_for", lambda conn: fake)

    await SyncService(get_sessionmaker()).sync_connection(cid)

    assert await _counts(cid) == (2, 1)
    assert await _apply(cid, _pr(7, open_=True, at=opened_7)) is False  # late redelivery
    assert await _counts(cid) == (2, 1)
    # A genuinely newer event still applies on top of the new baseline.
    closed_8 = datetime.now(UTC) + timedelta(minutes=1)
    assert await _apply(cid, _pr(8, open_=False, at=closed_8, bot=True)) is True
    assert await _counts(cid) == (1, 0)


# ------------------------------------------------------------------ the receiver
def _signed(secret: str, event: str, payload: dict) -> tuple[bytes, dict]:
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return body, {"X-Hub-Signature-256": sig, "X-GitHub-Event": event}


def _pr_payload(number: int, action: str, at: datetime, login: str = "alice") -> dict:
    return {
        "action": action,
        "repository": {"name": "api"},
        "pull_request": {
            "number": number,
            "title": "t",
            "updated_at": at.isoformat(),
            "created_at": at.isoformat(),
            "user": {"login": login},
            "html_url": f"https://example.invalid/pull/{number}",
        },
    }


def _add(client, label: str, secret: str) -> str:
    r = client.post(
        "/api/v1/providers",
        json={
            "provider_type": "github",
            "label": label,
            "scope": "org",
            "credential": "ghp_x",
            "webhook_secret": secret,
        },
    )
    assert r.status_code in (200, 201), r.text
    return next(
        c["id"]
        for c in client.get("/api/v1/providers").json()["connections"]
        if c["label"] == label
    )


@pytest.fixture
def two_connections(client):
    a = _add(client, "gh:alpha", "secret-a")
    b = _add(client, "gh:beta", "secret-b")
    for cid in (a, b):
        client.portal.call(lambda cid=cid: _seed(cid))
    return client, a, b


def _row(client, cid: str):
    return client.portal.call(lambda: repo_row(cid, "api"))


def test_signed_delivery_applies_only_to_its_own_connection(two_connections) -> None:
    client, a, b = two_connections
    body, headers = _signed("secret-a", "pull_request", _pr_payload(7, "opened", _t(5)))
    r = client.post(f"/api/v1/webhooks/{a}", content=body, headers=headers)
    assert r.status_code == 200 and r.json() == {"accepted": True, "updated": True}
    assert _row(client, a).open_prs == 1
    assert _row(client, b).open_prs == 0  # same-named repo on the other connection


def test_delivery_signed_for_another_connection_is_refused(two_connections) -> None:
    client, a, b = two_connections
    body, headers = _signed("secret-a", "pull_request", _pr_payload(7, "opened", _t(5)))
    r = client.post(f"/api/v1/webhooks/{b}", content=body, headers=headers)
    assert r.status_code == 401
    assert _row(client, b).open_prs == 0


def test_invalid_signature_changes_nothing(two_connections) -> None:
    client, a, _ = two_connections
    body, headers = _signed("not-the-secret", "pull_request", _pr_payload(7, "opened", _t(5)))
    assert client.post(f"/api/v1/webhooks/{a}", content=body, headers=headers).status_code == 401
    assert _row(client, a).open_prs == 0


def test_signed_redelivery_over_http_is_idempotent(two_connections) -> None:
    client, a, _ = two_connections
    body, headers = _signed(
        "secret-a", "pull_request", _pr_payload(7, "opened", _t(5), login="dependabot[bot]")
    )
    for _ in range(3):
        client.post(f"/api/v1/webhooks/{a}", content=body, headers=headers)
    row = _row(client, a)
    assert (row.open_prs, row.bot_prs) == (1, 1)
