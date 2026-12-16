"""Provider-side credential revocation is a connection state (#210).

Spec 013 named a refused credential on the sync ATTEMPT (``credential_rejected``). These tests
pin the connection-level half: the connection itself reports ``credential_status: rejected``
with the time the refusal was first observed, the card and ``GET /api/v1/access`` count it
without exposing the credential or the provider's error body, and replacing (or reconnecting)
the credential clears it. The rejection paths run the real GitHub and Gitea adapters under
respx; orchestration edge cases drive the production ``SyncService`` with a scripted provider.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

import hangar.services.sync as sync_mod
from hangar.domain.models import ProviderConnection, Repo, SyncReason
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import ConnectionRow
from hangar.providers.base import ProviderCredentialRejected
from hangar.services import connections as conn_service
from hangar.services.sync import SyncService
from tests.integration.sync_fakes import (
    FakeProvider,
    add_live_connection,
    connection_row,
    repo_names,
)

GH_API = "https://api.github.com"
GITEA = "https://gitea.example.com"
TOKEN = "ghp_revokedTokenValueForRejectionTests0123456"
NEW_TOKEN = "ghp_replacementTokenValueForRejectionTests01"
# A distinctive provider error body: it must never reach an API response.
PROVIDER_BODY = "Bad credentials-provider-body-marker"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _row(cid: str) -> ConnectionRow:
    async def get() -> ConnectionRow:
        async with get_sessionmaker()() as s:
            row = await s.get(ConnectionRow, cid)
            assert row is not None
            return row

    return _run(get())


def _card(client: TestClient, cid: str) -> dict:
    return next(c for c in client.get("/api/v1/providers").json()["connections"] if c["id"] == cid)


def _add(client: TestClient, provider_type: str) -> str:
    body: dict = {
        "provider_type": provider_type,
        "label": f"{provider_type}:acme",
        "scope": "org",
        "credential": TOKEN,
    }
    if provider_type == "gitea":
        body["base_url"] = GITEA
    r = client.post("/api/v1/providers", json=body)
    assert r.status_code == 201, r.text
    card = r.json()
    assert card["credential_status"] == "ok" and card["credential_rejected_at"] is None
    return str(card["id"])


def _refuse(router: respx.Router, provider_type: str) -> None:
    body = {"message": PROVIDER_BODY}
    if provider_type == "github":
        router.get(f"{GH_API}/orgs/acme/repos").mock(return_value=httpx.Response(401, json=body))
    else:
        router.get(f"{GITEA}/api/v1/orgs/acme/repos").mock(
            return_value=httpx.Response(401, json=body)
        )


# ------------------------------------------------------- acceptance: rejected, shown, counted
@pytest.mark.parametrize("provider_type", ["github", "gitea"])
def test_provider_401_marks_the_connection_rejected_with_the_time(
    client: TestClient, provider_type: str
) -> None:
    cid = _add(client, provider_type)
    before = datetime.now(UTC)
    with respx.mock(assert_all_called=True) as router:
        _refuse(router, provider_type)
        assert _run(SyncService().sync_connection(cid)) == 0

    row = _row(cid)
    assert row.last_attempt is not None
    assert row.last_attempt["reason"] == SyncReason.credential_rejected.value
    card = _card(client, cid)
    assert card["credential_status"] == "rejected"
    at = datetime.fromisoformat(card["credential_rejected_at"])
    assert at.tzinfo is not None and before <= at <= datetime.now(UTC)

    posture = client.get("/api/v1/access").json()
    assert posture["credentials"]["rejected"] == 1
    assert posture["credentials"]["ok"] == 0
    warning = next(w for w in posture["warnings"] if w["code"] == "rejected-credentials")
    assert "1 connection(s)" in warning["message"]

    # Neither the credential nor the provider's raw error body is exposed anywhere.
    for text in (
        client.get("/api/v1/providers").text,
        client.get("/api/v1/access").text,
        client.get("/api/v1/first-run").text,
    ):
        assert TOKEN not in text
        assert PROVIDER_BODY not in text


@pytest.mark.parametrize("provider_type", ["github", "gitea"])
def test_replacing_the_credential_clears_the_rejection(
    client: TestClient, provider_type: str
) -> None:
    cid = _add(client, provider_type)
    with respx.mock(assert_all_called=True) as router:
        _refuse(router, provider_type)
        _run(SyncService().sync_connection(cid))
    assert _card(client, cid)["credential_status"] == "rejected"

    r = client.put(f"/api/v1/providers/{cid}/credential", json={"credential": NEW_TOKEN})
    assert r.status_code == 200
    assert r.json()["credential_status"] == "ok"
    assert r.json()["credential_rejected_at"] is None
    assert NEW_TOKEN not in r.text
    assert _row(cid).credential_rejected_at is None
    posture = client.get("/api/v1/access").json()
    assert posture["credentials"]["rejected"] == 0
    assert all(w["code"] != "rejected-credentials" for w in posture["warnings"])


def test_a_webhook_secret_only_update_does_not_clear_the_rejection(client: TestClient) -> None:
    """Only a new credential answers a refused one; changing the webhook secret does not."""
    cid = _add(client, "github")
    with respx.mock(assert_all_called=True) as router:
        _refuse(router, "github")
        _run(SyncService().sync_connection(cid))
    r = client.put(
        f"/api/v1/providers/{cid}/credential", json={"webhook_secret": "new-hook-secret"}
    )
    assert r.status_code == 200
    assert r.json()["credential_status"] == "rejected"


def test_repeated_rejections_keep_the_first_observed_time(client: TestClient) -> None:
    cid = _add(client, "github")
    with respx.mock(assert_all_called=True) as router:
        _refuse(router, "github")
        _run(SyncService().sync_connection(cid))
        first = _row(cid).credential_rejected_at
        _run(SyncService().sync_connection(cid))
    assert first is not None
    assert _row(cid).credential_rejected_at == first


def test_an_unreadable_credential_reports_unreadable_before_rejected(client: TestClient) -> None:
    """Undecryptable is what to fix first; replacing the credential clears both."""
    from cryptography.fernet import Fernet

    from hangar.config import get_settings

    cid = _add(client, "github")
    with respx.mock(assert_all_called=True) as router:
        _refuse(router, "github")
        _run(SyncService().sync_connection(cid))
    get_settings().secret_key = Fernet.generate_key().decode()  # key lost / replaced
    assert _card(client, cid)["credential_status"] == "unreadable"
    assert _card(client, cid)["credential_rejected_at"] is None
    assert client.get("/api/v1/access").json()["credentials"]["rejected"] == 0


# ------------------------------------------------------------------ the repo picker's call
def test_repo_picker_rejection_is_recorded_and_named_without_the_body(client: TestClient) -> None:
    cid = _add(client, "github")
    with respx.mock(assert_all_called=True) as router:
        _refuse(router, "github")
        r = client.get(f"/api/v1/providers/{cid}/repos")
    assert r.status_code == 502
    assert "rejected this connection's credential" in r.json()["detail"]
    assert PROVIDER_BODY not in r.text and TOKEN not in r.text
    assert _card(client, cid)["credential_status"] == "rejected"


def test_repo_picker_listing_clears_a_recorded_rejection(client: TestClient) -> None:
    """The provider listing repos with the credential is the provider accepting it."""
    cid = _add(client, "github")
    with respx.mock(assert_all_called=True) as router:
        _refuse(router, "github")
        _run(SyncService().sync_connection(cid))
    assert _card(client, cid)["credential_status"] == "rejected"
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{GH_API}/orgs/acme/repos").mock(
            return_value=httpx.Response(200, json=[{"name": "api", "id": 1, "private": False}])
        )
        r = client.get(f"/api/v1/providers/{cid}/repos")
    assert r.status_code == 200, r.text
    assert [a["name"] for a in r.json()["available"]] == ["api"]
    assert _card(client, cid)["credential_status"] == "ok"


# ------------------------------------------------------------- orchestration (scripted provider)
@pytest.fixture
def fake(monkeypatch) -> FakeProvider:
    provider = FakeProvider()
    monkeypatch.setattr(sync_mod, "provider_for", lambda conn: provider)
    return provider


async def test_a_later_accepted_sync_clears_the_rejection(fake) -> None:
    """Restored at the provider (App reinstalled, token un-revoked): the state follows."""
    cid = await add_live_connection()
    fake.discover_error = ProviderCredentialRejected("GitHub rejected the credential (401)")
    await SyncService(get_sessionmaker()).sync_connection(cid)
    assert conn_service.credential_status(await connection_row(cid)) == "rejected"

    fake.discover_error = None
    fake.set_repos("api")
    await SyncService(get_sessionmaker()).sync_connection(cid)
    row = await connection_row(cid)
    assert row.credential_rejected_at is None
    assert conn_service.credential_status(row) == "ok"


async def test_a_rate_limit_or_outage_says_nothing_about_the_credential(fake) -> None:
    from hangar.providers.base import ProviderRateLimited

    cid = await add_live_connection()
    fake.discover_error = ProviderCredentialRejected("GitHub rejected the credential (401)")
    await SyncService(get_sessionmaker()).sync_connection(cid)
    for error in (ProviderRateLimited("quota"), RuntimeError("provider down")):
        fake.discover_error = error
        svc = SyncService(get_sessionmaker())
        await svc.sync_connection(cid)
        # Still rejected: neither outcome is the provider accepting the credential.
        assert conn_service.credential_status(await connection_row(cid)) == "rejected"


async def test_rejection_mid_cycle_stops_the_cycle_and_marks_the_connection(fake) -> None:
    """A credential revoked between the listing and the repos used to fail every remaining
    repo as a generic error and leave the connection looking healthy (#210 regression)."""
    cid = await add_live_connection()
    fake.set_repos("a", "b", "c")
    await SyncService(get_sessionmaker()).sync_connection(cid)
    assert await repo_names(cid) == {"a", "b", "c"}
    good = (await connection_row(cid)).last_sync_at

    def refuse(_previous: Repo | None) -> Repo:
        raise ProviderCredentialRejected("GitHub rejected the credential (401)")

    fake.behavior = {"a": refuse, "b": refuse, "c": refuse}
    fake.interrogated.clear()
    await SyncService(get_sessionmaker()).sync_connection(cid)

    row = await connection_row(cid)
    assert len(fake.interrogated) == 1  # stopped at the first refusal, not every repo
    assert row.last_attempt is not None
    assert row.last_attempt["reason"] == SyncReason.credential_rejected.value
    assert row.last_attempt["outcome"] == "failed"
    assert row.last_attempt["failed"] == 1 and row.last_attempt["deferred"] == 2
    assert row.last_sync_at == good
    assert conn_service.credential_status(row) == "rejected"
    assert await repo_names(cid) == {"a", "b", "c"}  # last good snapshots kept


async def test_a_refusal_of_a_credential_replaced_mid_sync_is_not_recorded(fake) -> None:
    """The verdict is about the credential the call used: a credential the operator replaced
    while the sync was in flight was never refused, so it must not be marked rejected."""
    cid = await add_live_connection()

    async def replaced_then_refused(connection: ProviderConnection):
        async with get_sessionmaker()() as s:
            await conn_service.replace_credential(s, cid, credential=NEW_TOKEN)
        raise ProviderCredentialRejected("GitHub rejected the credential (401)")

    fake.discover_repos = replaced_then_refused  # type: ignore[method-assign]
    await SyncService(get_sessionmaker()).sync_connection(cid)
    row = await connection_row(cid)
    assert row.last_attempt is not None
    assert row.last_attempt["reason"] == SyncReason.credential_rejected.value  # attempt: honest
    assert row.credential_rejected_at is None  # the NEW credential: not refused by anyone
    assert conn_service.credential_status(row) == "ok"


async def test_reconnecting_clears_the_rejection(fake) -> None:
    cid = await add_live_connection()
    fake.discover_error = ProviderCredentialRejected("GitHub refused to mint (404)")
    await SyncService(get_sessionmaker()).sync_connection(cid)
    async with get_sessionmaker()() as s:
        row = await s.get(ConnectionRow, cid)
        assert row is not None and row.credential_rejected_at is not None
        await conn_service.reconnect_connection(
            s, row, credential="-----BEGIN KEY-----x", app_id="1", installation_id=2
        )
    assert (await connection_row(cid)).credential_rejected_at is None


async def test_a_demo_fixture_is_never_marked_rejected() -> None:
    from hangar.persistence.db import create_all

    await create_all()
    async with get_sessionmaker()() as s:
        s.add(
            ConnectionRow(
                id="demo-x",
                label="demo:x",
                provider_type="github",
                scope="org",
                auth_mode="demo",
                is_demo=True,
                granted_capabilities=[],
            )
        )
        await s.commit()
        await conn_service.record_credential_verdict(
            s, "demo-x", rejected=True, credential_used=None
        )
        await s.commit()
        row = await s.get(ConnectionRow, "demo-x")
        assert row is not None
        assert row.credential_rejected_at is None
        assert conn_service.credential_status(row) == "demo"


def test_first_run_names_a_rejected_credential(client: TestClient) -> None:
    """The first-run guide used to fall back to "see the Providers screen for details"."""
    cid = _add(client, "github")
    with respx.mock(assert_all_called=True) as router:
        _refuse(router, "github")
        _run(SyncService().sync_connection(cid))
    step = next(
        s for s in client.get("/api/v1/first-run").json()["steps"] if s["id"] == "first_sync"
    )
    assert "the provider rejected the stored credential" in step["detail"]
