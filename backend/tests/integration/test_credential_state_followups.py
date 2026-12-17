"""Follow-ups to the connection-level credential state (#210, after #252).

#252 made a provider-refused credential a connection state that the poller and the repo
picker record. Three gaps remained, each pinned here:

1. The agent API's connection list (``GET /api/v1/agent/whoami``) reports each in-scope
   connection's credential state, never the credential or the provider's error body.
2. The one-off reads outside the poller — an agent verification and a remediation check
   ("Check with provider") — record a refusal on the connection through the same service
   path and race guard as sync, while their own outcome stays honest (nothing verified). A
   rate limit or an outage changes nothing.
3. Entering or leaving ``rejected`` is audited: actor ``system`` when Hangar detected it,
   the operator when a replace or reconnect cleared it. No secret is in any entry.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import get_args

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import select

import hangar.api.repos as repos_api
import hangar.providers.registry as registry
import hangar.services.sync as sync_mod
from hangar.agent_contract import CredentialState
from hangar.domain.models import PrState
from hangar.persistence.crypto import encrypt
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AuditRow, ConnectionRow, RepoRow
from hangar.providers.base import (
    ProviderCredentialRejected,
    ProviderRateLimited,
    PullRequestStatus,
)
from hangar.services import connections as conn_service
from hangar.services.sync import SyncService
from tests.integration.agent_support import agent_app, bearer, issue, run
from tests.integration.sync_fakes import FakeProvider as SyncFake
from tests.integration.sync_fakes import add_live_connection, connection_row
from tests.integration.test_verified_remediation import (
    LIVE,
    REPO,
    WRITE_CAPS,
    ScriptedProvider,
    _seed_live,
)

TOKEN = "ghp_test"  # what _seed_live stores, encrypted
NEW_TOKEN = "ghp_replacementTokenForFollowupTests0123456789"
PROVIDER_BODY = "Bad credentials-provider-body-marker"
REFUSED = ProviderCredentialRejected(f"GitHub rejected the credential (401) {PROVIDER_BODY}")
WHOAMI = "/api/v1/agent/whoami"
VERIFY = ["findings:read", "verify"]


async def _row(cid: str = LIVE) -> ConnectionRow:
    async with get_sessionmaker()() as s:
        row = await s.get(ConnectionRow, cid)
        assert row is not None
        return row


async def _credential_audits() -> list[AuditRow]:
    async with get_sessionmaker()() as s:
        rows = await s.execute(
            select(AuditRow)
            .where(
                AuditRow.check_label.in_(
                    [
                        conn_service.CREDENTIAL_REJECTED_LABEL,
                        conn_service.CREDENTIAL_RESTORED_LABEL,
                    ]
                )
            )
            .order_by(AuditRow.id)
        )
        return list(rows.scalars())


async def _mark_rejected(cid: str = LIVE) -> None:
    async with get_sessionmaker()() as s:
        row = await s.get(ConnectionRow, cid)
        assert row is not None
        await conn_service.record_credential_verdict(
            s, cid, rejected=True, credential_used=row.credential_ciphertext, detected_by="test"
        )
        await s.commit()


def _assert_no_secret(*texts: str) -> None:
    for text in texts:
        assert TOKEN not in text
        assert NEW_TOKEN not in text
        assert PROVIDER_BODY not in text


# =============================================================== 1. the agent API (whoami)
def test_the_agent_contract_names_every_credential_state() -> None:
    """The agent enum and the connection card's state are the same set (no drift)."""
    assert {s.value for s in CredentialState} == set(get_args(conn_service.CredentialStatus))


def test_whoami_reports_each_connections_credential_state(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:
        run(_seed_live(WRITE_CAPS))
        token, _ = issue(c, ["gh-main", LIVE])
        conns = {
            x["connection_id"]: x
            for x in c.get(WHOAMI, headers=bearer(token)).json()["connections"]
        }
        assert conns["gh-main"]["credential_status"] == "demo"
        assert conns["gh-main"]["credential_rejected_at"] is None
        assert conns[LIVE]["credential_status"] == "ok"
        assert conns[LIVE]["credential_rejected_at"] is None

        before = datetime.now(UTC)
        run(_mark_rejected())
        r = c.get(WHOAMI, headers=bearer(token))
        live = next(x for x in r.json()["connections"] if x["connection_id"] == LIVE)
        assert live["credential_status"] == "rejected"
        at = datetime.fromisoformat(live["credential_rejected_at"])
        assert at.tzinfo is not None and before <= at <= datetime.now(UTC)
        _assert_no_secret(r.text)


def test_whoami_reports_missing_and_unreadable_credentials(monkeypatch) -> None:
    from cryptography.fernet import Fernet

    async def add_missing() -> None:
        async with get_sessionmaker()() as s:
            s.add(
                ConnectionRow(
                    id="nocred",
                    label="gh:nocred",
                    provider_type="github",
                    scope="org",
                    auth_mode="pat",
                    owner="nocred",
                    is_demo=False,
                    granted_capabilities=["read_settings"],
                    created_at=datetime.now(UTC),
                )
            )
            await s.commit()

    with agent_app(monkeypatch) as c:
        run(_seed_live(WRITE_CAPS))
        run(add_missing())
        token, _ = issue(c, [LIVE, "nocred"])
        run(_mark_rejected())
        from hangar.config import get_settings

        get_settings().secret_key = Fernet.generate_key().decode()  # key lost / replaced
        conns = {
            x["connection_id"]: x
            for x in c.get(WHOAMI, headers=bearer(token)).json()["connections"]
        }
        assert conns["nocred"]["credential_status"] == "missing"
        # Undecryptable is what to fix first (as on the card); no rejection time is shown.
        assert conns[LIVE]["credential_status"] == "unreadable"
        assert conns[LIVE]["credential_rejected_at"] is None


# ====================================================== 2a. the agent verification read
def _seed_live_for_agent() -> None:
    run(_seed_live(WRITE_CAPS))


def _verify(c: TestClient, token: str) -> dict:
    r = c.post(
        f"/api/v1/agent/repos/{LIVE}/{REPO}/verifications",
        json={"check_ids": ["security_md"]},
        headers=bearer(token),
    )
    assert r.status_code == 202, r.text
    vid = r.json()["verification_id"]
    polled = c.get(f"/api/v1/agent/verifications/{vid}", headers=bearer(token))
    assert polled.status_code == 200
    _assert_no_secret(r.text, polled.text)
    return polled.json()


@pytest.fixture
def agent(monkeypatch):
    with agent_app(monkeypatch) as c:
        _seed_live_for_agent()
        provider = ScriptedProvider()
        monkeypatch.setattr(registry, "provider_for", lambda connection: provider)
        token, _ = issue(c, [LIVE], scopes=VERIFY)
        yield c, provider, token


def test_a_refused_verification_read_marks_the_connection_and_verifies_nothing(agent) -> None:
    c, provider, token = agent
    provider.read_error = REFUSED
    v = _verify(c, token)
    assert (v["status"], v["error_code"], v["outcome"]) == ("failed", "credential_rejected", None)
    assert "replace the credential or reconnect" in v["guidance"]
    assert v["checks"][0]["after"] is None  # nothing was read, so nothing is claimed

    row = run(_row())
    assert conn_service.credential_status(row) == "rejected"
    assert row.credential_rejected_at is not None
    # The cached snapshot is untouched.
    assert run(_repo()).last_evaluated_at.replace(tzinfo=UTC) == datetime(2026, 1, 1, tzinfo=UTC)
    audits = run(_credential_audits())
    assert [(a.actor, a.check_label) for a in audits] == [
        ("system", conn_service.CREDENTIAL_REJECTED_LABEL)
    ]
    assert "agent verification read" in audits[0].result
    whoami = c.get(WHOAMI, headers=bearer(token)).json()
    assert whoami["connections"][0]["credential_status"] == "rejected"


@pytest.mark.parametrize(
    "error",
    [ProviderRateLimited("quota", retry_after_seconds=60), RuntimeError("provider down")],
    ids=["rate_limit", "outage"],
)
def test_a_rate_limit_or_outage_in_a_verification_changes_no_credential_state(
    agent, error: Exception
) -> None:
    c, provider, token = agent
    provider.read_error = error
    v = _verify(c, token)
    assert (v["status"], v["error_code"]) == ("failed", "provider_unavailable")
    assert conn_service.credential_status(run(_row())) == "ok"
    assert run(_credential_audits()) == []


def test_a_rate_limit_does_not_clear_a_recorded_rejection(agent) -> None:
    c, provider, token = agent
    run(_mark_rejected())
    provider.read_error = ProviderRateLimited("quota")
    _verify(c, token)
    assert conn_service.credential_status(run(_row())) == "rejected"


def test_an_answered_verification_read_clears_a_recorded_rejection(agent) -> None:
    """The provider answered a read made with this credential: it accepts it again."""
    c, provider, token = agent
    run(_mark_rejected())
    provider.passes = {"security_md"}
    v = _verify(c, token)
    assert v["status"] == "completed"
    row = run(_row())
    assert row.credential_rejected_at is None
    assert conn_service.credential_status(row) == "ok"
    audits = run(_credential_audits())
    assert [(a.actor, a.check_label) for a in audits] == [
        ("system", conn_service.CREDENTIAL_REJECTED_LABEL),
        ("system", conn_service.CREDENTIAL_RESTORED_LABEL),
    ]


def test_a_refusal_of_a_credential_replaced_during_the_read_is_not_recorded(agent) -> None:
    """The verdict is about the credential the read used, as in sync (#252's race guard)."""
    c, provider, token = agent

    class ReplacedThenRefused(ScriptedProvider):
        async def interrogate(self, connection, repo_id, *, previous=None):
            async with get_sessionmaker()() as s:
                await conn_service.replace_credential(s, LIVE, credential=NEW_TOKEN)
            raise REFUSED

    swapped = ReplacedThenRefused()
    registry_patch = pytest.MonkeyPatch()
    registry_patch.setattr(registry, "provider_for", lambda connection: swapped)
    try:
        v = _verify(c, token)
    finally:
        registry_patch.undo()
    assert v["error_code"] == "credential_rejected"  # the read's own outcome: honest
    row = run(_row())
    assert row.credential_rejected_at is None  # the NEW credential was refused by nobody
    assert conn_service.credential_status(row) == "ok"
    assert run(_credential_audits()) == []


async def _repo() -> RepoRow:
    async with get_sessionmaker()() as s:
        row = await s.get(RepoRow, (REPO, LIVE))
        assert row is not None
        return row


# ===================================================== 2b. the remediation check (reconcile)
def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture
def live(client: TestClient, monkeypatch) -> tuple[TestClient, ScriptedProvider]:
    _run(_seed_live(WRITE_CAPS))
    provider = ScriptedProvider()
    monkeypatch.setattr(repos_api, "provider_for", lambda connection: provider)
    return client, provider


def _url(check: str, action: str) -> str:
    return f"/api/v1/repos/{LIVE}/{REPO}/checks/{check}/{action}"


def test_a_refused_pr_read_marks_the_connection_and_changes_nothing_else(live) -> None:
    client, provider = live
    assert client.post(_url("security_md", "remediate"), json={"kind": "config_pr"}).status_code
    provider.pr_error = REFUSED
    r = client.post(_url("security_md", "reconcile"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "pr_open"  # unchanged: a refusal is not evidence of anything
    assert body["remediation"]["reconcile_error"] == "provider_unavailable"
    assert body["audit"]["outcome"] == "provider_unavailable"
    assert "refused this connection's credential" in body["audit"]["result"]
    _assert_no_secret(r.text)

    row = _run(_row())
    assert conn_service.credential_status(row) == "rejected"
    audits = _run(_credential_audits())
    assert [(a.actor, a.check_label) for a in audits] == [
        ("system", conn_service.CREDENTIAL_REJECTED_LABEL)
    ]
    assert "remediation check" in audits[0].result
    card = next(x for x in client.get("/api/v1/providers").json()["connections"] if x["id"] == LIVE)
    assert card["credential_status"] == "rejected"


@pytest.mark.parametrize(
    "error",
    [ProviderRateLimited("quota"), ConnectionError("github down")],
    ids=["rate_limit", "outage"],
)
def test_a_rate_limited_or_failed_pr_read_changes_no_credential_state(
    live, error: Exception
) -> None:
    client, provider = live
    client.post(_url("security_md", "remediate"), json={"kind": "config_pr"})
    provider.pr_error = error
    body = client.post(_url("security_md", "reconcile")).json()
    assert "credential" not in body["audit"]["result"]
    assert conn_service.credential_status(_run(_row())) == "ok"
    assert _run(_credential_audits()) == []


def test_a_refused_verification_after_a_merge_marks_the_connection(live) -> None:
    client, provider = live
    client.post(_url("security_md", "remediate"), json={"kind": "config_pr"})
    provider.merged()
    provider.read_error = REFUSED
    body = client.post(_url("security_md", "reconcile")).json()
    # The merge evidence is recorded; the verification honestly could not be made.
    assert body["state"] == "merged"
    assert body["remediation"]["reconcile_error"] == "verification_unavailable"
    outcomes = [a["outcome"] for a in body["audits"]]
    assert outcomes == ["pr_merged", "verification_unavailable"]
    assert "refused this connection's credential" in body["audits"][-1]["result"]
    assert "verified" not in body["remediation"]["state"]
    assert conn_service.credential_status(_run(_row())) == "rejected"


def test_an_answered_pr_read_clears_a_recorded_rejection(live) -> None:
    client, provider = live
    client.post(_url("security_md", "remediate"), json={"kind": "config_pr"})
    _run(_mark_rejected())
    provider.pr = PullRequestStatus(101, PrState.open, None, None, None)
    assert client.post(_url("security_md", "reconcile")).status_code == 200
    assert conn_service.credential_status(_run(_row())) == "ok"


def test_the_github_pr_read_names_a_refused_credential() -> None:
    """The adapter tells a refused credential from an outage on the PR read, as on its
    snapshot reads; a 404 and a 5xx keep their meaning."""
    from hangar.domain.models import ProviderConnection, Repo
    from hangar.providers.github.adapter import GitHubAdapter

    conn = ProviderConnection(
        id="c", label="gh:acme", provider_type="github", scope="org", auth_mode="pat"
    )
    conn.token = TOKEN
    repo = Repo(id="api", connection_id="c")
    url = "https://api.github.com/repos/acme/api/pulls/7"
    provider = GitHubAdapter()
    with respx.mock(assert_all_called=True) as router:
        router.get(url).mock(return_value=httpx.Response(401, json={"message": PROVIDER_BODY}))
        with pytest.raises(ProviderCredentialRejected) as caught:
            _run(provider.pull_request_status(conn, repo, 7))
        assert PROVIDER_BODY not in str(caught.value)
    with respx.mock(assert_all_called=True) as router:
        router.get(url).mock(return_value=httpx.Response(404, json={}))
        with pytest.raises(LookupError):
            _run(provider.pull_request_status(conn, repo, 7))
    with respx.mock(assert_all_called=True) as router:
        router.get(url).mock(return_value=httpx.Response(503, json={}))
        with pytest.raises(Exception) as other:
            _run(provider.pull_request_status(conn, repo, 7))
        assert not isinstance(other.value, ProviderCredentialRejected)


# ================================================================ 3. the audit trail
@pytest.fixture
def fake(monkeypatch) -> SyncFake:
    provider = SyncFake()
    monkeypatch.setattr(sync_mod, "provider_for", lambda conn: provider)
    return provider


async def test_sync_audits_entering_and_leaving_rejected_once_each(fake) -> None:
    cid = await add_live_connection()
    fake.discover_error = REFUSED
    await SyncService(get_sessionmaker()).sync_connection(cid)
    await SyncService(get_sessionmaker()).sync_connection(cid)  # still refused: no new entry
    fake.discover_error = ProviderRateLimited("quota")
    await SyncService(get_sessionmaker()).sync_connection(cid)  # says nothing: no entry
    fake.discover_error = None
    fake.set_repos("api")
    await SyncService(get_sessionmaker()).sync_connection(cid)
    await SyncService(get_sessionmaker()).sync_connection(cid)  # still accepted: no entry

    audits = await _credential_audits()
    assert [(a.actor, a.check_label, a.repo_id) for a in audits] == [
        ("system", conn_service.CREDENTIAL_REJECTED_LABEL, "-"),
        ("system", conn_service.CREDENTIAL_RESTORED_LABEL, "-"),
    ]
    assert all(a.connection_label == "gh:acme" for a in audits)
    assert "sync" in audits[0].result and "sync" in audits[1].result
    for a in audits:
        _assert_no_secret(a.result, a.check_label, a.pr_url or "")
        assert "ghp_faketoken" not in a.result
    assert conn_service.credential_status(await connection_row(cid)) == "ok"


def test_replacing_a_rejected_credential_is_audited_with_the_operator(client) -> None:
    _run(_seed_live(WRITE_CAPS))
    _run(_mark_rejected())
    r = client.put(f"/api/v1/providers/{LIVE}/credential", json={"credential": NEW_TOKEN})
    assert r.status_code == 200 and r.json()["credential_status"] == "ok"
    audits = _run(_credential_audits())
    assert [(a.actor, a.check_label) for a in audits] == [
        ("system", conn_service.CREDENTIAL_REJECTED_LABEL),
        ("local-operator", conn_service.CREDENTIAL_RESTORED_LABEL),
    ]
    assert "replaced" in audits[-1].result
    listed = client.get("/api/v1/providers/audit")
    assert listed.status_code == 200
    labels = [e["check_label"] for e in listed.json()]
    assert conn_service.CREDENTIAL_RESTORED_LABEL in labels
    _assert_no_secret(listed.text)

    # A replacement that leaves nothing rejected behind writes no credential entry.
    client.put(f"/api/v1/providers/{LIVE}/credential", json={"credential": TOKEN + "x"})
    client.put(f"/api/v1/providers/{LIVE}/credential", json={"webhook_secret": "hook"})
    assert len(_run(_credential_audits())) == 2


def test_a_webhook_secret_change_on_a_rejected_connection_is_not_a_restore(client) -> None:
    _run(_seed_live(WRITE_CAPS))
    _run(_mark_rejected())
    r = client.put(f"/api/v1/providers/{LIVE}/credential", json={"webhook_secret": "hook"})
    assert r.json()["credential_status"] == "rejected"
    assert [a.check_label for a in _run(_credential_audits())] == [
        conn_service.CREDENTIAL_REJECTED_LABEL
    ]


async def test_reconnecting_a_rejected_connection_is_audited_with_its_actor(fake) -> None:
    cid = await add_live_connection()
    fake.discover_error = REFUSED
    await SyncService(get_sessionmaker()).sync_connection(cid)
    async with get_sessionmaker()() as s:
        row = await s.get(ConnectionRow, cid)
        assert row is not None
        await conn_service.reconnect_connection(
            s,
            row,
            credential="-----BEGIN KEY-----x",
            app_id="1",
            installation_id=2,
            actor="ops@example.com",
        )
    audits = await _credential_audits()
    assert [(a.actor, a.check_label) for a in audits] == [
        ("system", conn_service.CREDENTIAL_REJECTED_LABEL),
        ("ops@example.com", conn_service.CREDENTIAL_RESTORED_LABEL),
    ]
    assert "BEGIN KEY" not in audits[-1].result
    assert (await connection_row(cid)).credential_rejected_at is None


async def test_reconnecting_a_healthy_connection_writes_no_credential_entry(fake) -> None:
    cid = await add_live_connection()
    async with get_sessionmaker()() as s:
        row = await s.get(ConnectionRow, cid)
        assert row is not None
        await conn_service.reconnect_connection(
            s, row, credential="-----BEGIN KEY-----x", app_id="1", installation_id=2
        )
    assert await _credential_audits() == []


def test_the_repo_picker_audits_the_refusal_it_detects(client) -> None:
    r = client.post(
        "/api/v1/providers",
        json={
            "provider_type": "github",
            "label": "github:acme",
            "scope": "org",
            "credential": NEW_TOKEN,
        },
    )
    cid = r.json()["id"]
    with respx.mock(assert_all_called=True) as router:
        router.get("https://api.github.com/orgs/acme/repos").mock(
            return_value=httpx.Response(401, json={"message": PROVIDER_BODY})
        )
        assert client.get(f"/api/v1/providers/{cid}/repos").status_code == 502
    audits = _run(_credential_audits())
    assert [(a.actor, a.connection_label) for a in audits] == [("system", "github:acme")]
    assert "repo listing" in audits[0].result
    _assert_no_secret(audits[0].result)


async def test_the_audit_survives_a_stale_row_in_the_callers_session() -> None:
    """The race guard reloads the row: a caller that loaded it before the provider call and
    then saw the credential replaced must not record the old credential's refusal (#252's
    repo picker holds such a row)."""
    cid = await add_live_connection()
    async with get_sessionmaker()() as caller:
        stale = await caller.get(ConnectionRow, cid)
        assert stale is not None
        used = stale.credential_ciphertext
        async with get_sessionmaker()() as operator:
            await conn_service.replace_credential(operator, cid, credential=NEW_TOKEN)
        await conn_service.record_credential_verdict(
            caller, cid, rejected=True, credential_used=used, detected_by="repo listing"
        )
        await caller.commit()
    row = await connection_row(cid)
    assert row.credential_rejected_at is None
    assert await _credential_audits() == []


def test_encrypt_is_what_seeded_the_live_connection() -> None:
    """Guard for the fixtures above: the seeded credential round-trips (so a refusal is
    recorded against it, not dropped by the race guard)."""
    from hangar.persistence.crypto import decrypt

    assert decrypt(encrypt(TOKEN)) == TOKEN
