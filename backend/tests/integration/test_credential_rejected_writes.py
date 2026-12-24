"""A provider-refused credential on the remediation WRITE paths is a connection state (#256).

#252 and its follow-up made a refused credential a connection state on every provider READ
(sync, the repo picker, an agent verification, "Check with provider"). The remaining paths
are pinned here:

1. Operator remediation — the preview and the write (``remediation-preview`` /
   ``remediate``): a refusal marks the connection ``rejected`` through
   ``services.connections.record_read_verdict`` (same replaced-in-flight guard, same
   ``system`` audit entry), and the response names it (``credential_rejected``) instead of a
   generic failure; the attempt is audited as failed, never as written.
2. Bulk remediation (spec 011): a refused preview excludes the target as
   ``credential_rejected``; a refused write fails it as ``credential_rejected`` and defers the
   connection's remaining targets unsent. Never ``succeeded``, never silently skipped.
3. The agent fix-PR preview and write (spec 012): the plan's reason and the write's error code
   name the refusal.

A preview or write the provider answers clears a recorded refusal; a rate limit, an outage or
a 403 on one resource changes nothing. The real GitHub adapter (under respx) and the real
Gitea client translate a 401 — and a refused GitHub App token mint — into the neutral
``ProviderCredentialRejected`` on writes as well as reads.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from datetime import UTC, datetime

import httpx
import pytest
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import select

import hangar.api.repos as repos_api
from hangar.config import get_settings
from hangar.domain.checks import all_checks
from hangar.domain.models import Capability, ProviderConnection, RemediationKind, Repo
from hangar.persistence.crypto import encrypt
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import (
    AgentFixRequestRow,
    AuditRow,
    BulkTargetRow,
    ConnectionRow,
    RepoRow,
)
from hangar.providers.base import (
    CorrectionRequest,
    ProviderCredentialRejected,
    ProviderRateLimited,
)
from hangar.providers.gitea.adapter import GiteaAdapter
from hangar.providers.github.adapter import GitHubAdapter
from hangar.services import connections as conn_service
from tests.integration.agent_support import agent_app, bearer, issue, run
from tests.integration.remediation_fakes import GITEA_API, GITHUB_API, FakeGitea, FakeGitHub
from tests.integration.test_verified_remediation import (
    LIVE,
    REPO,
    WRITE_CAPS,
    ScriptedProvider,
    _seed_live,
)

TOKEN = "ghp_test"  # what _seed_live stores, encrypted
NEW_TOKEN = "ghp_replacementTokenForWriteTests0123456789"
PROVIDER_BODY = "Bad credentials-provider-body-marker"
REFUSED = ProviderCredentialRejected(f"GitHub rejected the credential (401) {PROVIDER_BODY}")
EVALUATED = [c.id for c in all_checks()]


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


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


def _labels() -> list[tuple[str, str]]:
    return [(a.actor, a.check_label) for a in _run(_credential_audits())]


def _assert_no_secret(*texts: str, tokens: tuple[str, ...] = (TOKEN, NEW_TOKEN)) -> None:
    for text in texts:
        for token in tokens:
            assert token not in text
        assert PROVIDER_BODY not in text
        assert "Bad credentials" not in text  # the provider's error body is never echoed


# ==================================================== 1. operator remediation (scripted)
class RefusingProvider(ScriptedProvider):
    """The scripted provider of spec 009's tests, whose preview can also fail."""

    def __init__(self) -> None:
        super().__init__()
        self.plan_error: Exception | None = None

    async def plan_correction(self, connection, request):
        if self.plan_error is not None:
            self.calls.append("plan")
            raise self.plan_error
        return await super().plan_correction(connection, request)


@pytest.fixture
def live(client: TestClient, monkeypatch) -> tuple[TestClient, RefusingProvider]:
    _run(_seed_live(WRITE_CAPS))
    provider = RefusingProvider()
    monkeypatch.setattr(repos_api, "provider_for", lambda connection: provider)
    return client, provider


def _url(check: str, action: str) -> str:
    return f"/api/v1/repos/{LIVE}/{REPO}/checks/{check}/{action}"


@pytest.mark.parametrize(
    ("check", "kind"),
    [("security_md", "config_pr"), ("dependabot_security_updates", "settings_patch")],
)
def test_a_refused_write_marks_the_connection_and_fails_with_a_credential_reason(
    live, check: str, kind: str
) -> None:
    client, provider = live
    provider.correct_error = REFUSED
    r = client.post(_url(check, "remediate"), json={"kind": kind})
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "credential_rejected"
    assert "refused this connection's credential" in detail["message"]
    # The attempt is audited as FAILED — never as a PR opened or a setting applied.
    assert detail["audit"]["outcome"] == "failed"
    assert "refused this connection's credential" in detail["audit"]["result"]
    _assert_no_secret(r.text)

    row = _run(_row())
    assert conn_service.credential_status(row) == "rejected"
    audits = _run(_credential_audits())
    assert [(a.actor, a.check_label, a.repo_id) for a in audits] == [
        ("system", conn_service.CREDENTIAL_REJECTED_LABEL, "-")
    ]
    assert "remediation write" in audits[0].result
    _assert_no_secret(audits[0].result)
    card = next(x for x in client.get("/api/v1/providers").json()["connections"] if x["id"] == LIVE)
    assert card["credential_status"] == "rejected"


def test_a_refused_write_against_a_reviewed_plan_is_recorded_too(live) -> None:
    """The consented-plan path re-reads the plan first; a refusal there is the same state."""
    client, provider = live
    preview = client.get(_url("security_md", "remediation-preview")).json()
    provider.plan_error = REFUSED
    r = client.post(
        _url("security_md", "remediate"),
        json={"kind": "config_pr", "plan_digest": preview["plan_digest"]},
    )
    assert r.status_code == 502 and r.json()["detail"]["code"] == "credential_rejected"
    assert "correct:config_pr" not in provider.calls  # nothing was written after the refusal
    assert conn_service.credential_status(_run(_row())) == "rejected"


def test_a_refused_preview_marks_the_connection_and_proposes_nothing(live) -> None:
    client, provider = live
    provider.plan_error = REFUSED
    r = client.get(_url("security_md", "remediation-preview"))
    assert r.status_code == 502, r.text
    assert r.json()["detail"]["code"] == "credential_rejected"
    _assert_no_secret(r.text)
    assert conn_service.credential_status(_run(_row())) == "rejected"
    audits = _run(_credential_audits())
    assert [a.check_label for a in audits] == [conn_service.CREDENTIAL_REJECTED_LABEL]
    assert "remediation preview" in audits[0].result

    # A preview writes nothing else: no correction attempt is audited.
    async def corrections() -> list[AuditRow]:
        async with get_sessionmaker()() as s:
            return list(
                (await s.execute(select(AuditRow).where(AuditRow.check_id.is_not(None)))).scalars()
            )

    assert _run(corrections()) == []


@pytest.mark.parametrize(
    "error",
    [ProviderRateLimited("quota"), ConnectionError("github down")],
    ids=["rate_limit", "outage"],
)
def test_a_rate_limited_or_failed_write_changes_no_credential_state(live, error) -> None:
    client, provider = live
    provider.correct_error = error
    r = client.post(_url("security_md", "remediate"), json={"kind": "config_pr"})
    assert r.status_code == 502 and r.json()["detail"]["code"] == "correction_failed"
    provider.correct_error = None
    provider.plan_error = error
    r = client.get(_url("security_md", "remediation-preview"))
    assert r.status_code == 502 and r.json()["detail"]["code"] == "provider_unavailable"
    assert conn_service.credential_status(_run(_row())) == "ok"
    assert _run(_credential_audits()) == []


def test_a_rate_limit_does_not_clear_a_recorded_rejection(live) -> None:
    client, provider = live
    _run(_mark_rejected())
    provider.correct_error = ProviderRateLimited("quota")
    client.post(_url("security_md", "remediate"), json={"kind": "config_pr"})
    assert conn_service.credential_status(_run(_row())) == "rejected"


def test_an_accepted_write_clears_a_recorded_rejection(live) -> None:
    client, _provider = live
    _run(_mark_rejected())
    r = client.post(_url("security_md", "remediate"), json={"kind": "config_pr"})
    assert r.status_code == 200, r.text
    row = _run(_row())
    assert row.credential_rejected_at is None
    assert conn_service.credential_status(row) == "ok"
    audits = _run(_credential_audits())
    assert [(a.actor, a.check_label) for a in audits] == [
        ("system", conn_service.CREDENTIAL_REJECTED_LABEL),
        ("system", conn_service.CREDENTIAL_RESTORED_LABEL),
    ]
    assert "remediation write" in audits[-1].result


def test_an_answered_preview_clears_a_recorded_rejection(live) -> None:
    client, _provider = live
    _run(_mark_rejected())
    assert client.get(_url("security_md", "remediation-preview")).status_code == 200
    assert conn_service.credential_status(_run(_row())) == "ok"
    assert "remediation preview" in _run(_credential_audits())[-1].result


@pytest.mark.parametrize("kind", ["deep_link", "report"])
def test_a_link_or_report_says_nothing_about_the_credential(live, kind: str) -> None:
    """Neither calls the provider, so neither may clear a recorded refusal."""
    client, _provider = live
    _run(_mark_rejected())
    assert (
        client.get(_url("security_md", "remediation-preview"), params={"kind": kind}).status_code
        == 200
    )
    client.post(_url("security_md", "remediate"), json={"kind": kind})
    assert conn_service.credential_status(_run(_row())) == "rejected"
    assert len(_run(_credential_audits())) == 1


def test_a_refusal_of_a_credential_replaced_during_the_write_is_not_recorded(
    client: TestClient, monkeypatch
) -> None:
    """The verdict is about the credential the write used (#252's race guard)."""
    _run(_seed_live(WRITE_CAPS))

    class ReplacedThenRefused(RefusingProvider):
        async def correct(self, connection, request):
            async with get_sessionmaker()() as s:
                await conn_service.replace_credential(s, LIVE, credential=NEW_TOKEN)
            raise REFUSED

    monkeypatch.setattr(repos_api, "provider_for", lambda connection: ReplacedThenRefused())
    r = client.post(_url("security_md", "remediate"), json={"kind": "config_pr"})
    # The write's own outcome stays honest: it was refused.
    assert r.status_code == 502 and r.json()["detail"]["code"] == "credential_rejected"
    row = _run(_row())
    assert row.credential_rejected_at is None  # the NEW credential was refused by nobody
    assert _run(_credential_audits()) == []


def test_a_demo_connection_records_no_credential_state(client: TestClient, monkeypatch) -> None:
    _run(_seed_live(WRITE_CAPS, is_demo=True))
    provider = RefusingProvider()
    provider.correct_error = REFUSED
    monkeypatch.setattr(repos_api, "provider_for", lambda connection: provider)
    client.post(_url("security_md", "remediate"), json={"kind": "config_pr"})
    assert _run(_row()).credential_rejected_at is None
    assert _run(_credential_audits()) == []


# ============================================ 1b. the real GitHub adapter under respx
async def _seed_github(cid: str, token: str, repos: list[str], fails: list[str]) -> None:
    async with get_sessionmaker()() as s:
        s.add(
            ConnectionRow(
                id=cid, label=f"gh:{cid}", provider_type="github", scope="org",
                auth_mode="pat", owner=cid, base_url="https://github.com", is_demo=False,
                granted_capabilities=WRITE_CAPS, credential_ciphertext=encrypt(token),
                created_at=datetime.now(UTC),
            )
        )  # fmt: skip
        await s.flush()
        for name in repos:
            s.add(
                RepoRow(
                    id=name, connection_id=cid, description="", default_branch="main",
                    fails=fails, unknowns=[], evaluated=EVALUATED,
                    last_evaluated_at=datetime.now(UTC), alerts={}, pull_requests=[],
                )
            )  # fmt: skip
        await s.commit()


GH_TOKEN = "ghp_writes_SECRET_0123456789abcdef"


@pytest.fixture
def github(client: TestClient) -> Iterator[tuple[TestClient, FakeGitHub]]:
    _run(
        _seed_github(
            "acme",
            GH_TOKEN,
            ["api"],
            ["security_md", "dependabot_security_updates", "private_vulnerability_reporting"],
        )
    )
    fake = FakeGitHub(owner="acme", name="api")
    with respx.mock(base_url=GITHUB_API, assert_all_called=False) as mock:
        fake.install(mock)
        yield client, fake


def _gh_url(check: str, action: str) -> str:
    return f"/api/v1/repos/acme/api/checks/{check}/{action}"


@pytest.mark.parametrize(
    ("check", "kind"),
    [
        ("security_md", "config_pr"),
        ("dependabot_security_updates", "settings_patch"),
        ("private_vulnerability_reporting", "settings_patch"),
    ],
)
def test_github_a_401_on_a_write_is_a_rejected_credential(github, check: str, kind: str) -> None:
    client, fake = github
    fake.refuse_writes = True  # the reads are answered; the first write is refused
    r = client.post(_gh_url(check, "remediate"), json={"kind": kind})
    assert r.status_code == 502, r.text
    assert r.json()["detail"]["code"] == "credential_rejected"
    assert any(m != "GET" for m, _ in fake.requests)  # the write was attempted, and refused
    assert fake.writes == [] and fake.violations == []
    _assert_no_secret(r.text, tokens=(GH_TOKEN,))
    assert conn_service.credential_status(_run(_row("acme"))) == "rejected"
    assert [a for a, _ in _labels()] == ["system"]
    assert not fake.alerts_on and not fake.security_updates_on and not fake.pvr_on


@pytest.mark.parametrize(
    "check", ["security_md", "dependabot_security_updates", "private_vulnerability_reporting"]
)
def test_github_a_401_on_a_preview_read_is_a_rejected_credential(github, check: str) -> None:
    """Including the settings read-back a settings preview makes: a refusal is not an
    unreadable setting (no plan is built on a guess)."""
    client, fake = github
    fake.credential_refused = True
    r = client.get(_gh_url(check, "remediation-preview"))
    assert r.status_code == 502, r.text
    assert r.json()["detail"]["code"] == "credential_rejected"
    _assert_no_secret(r.text, tokens=(GH_TOKEN,))
    assert conn_service.credential_status(_run(_row("acme"))) == "rejected"


def test_github_a_403_on_a_write_is_not_a_credential_state(github) -> None:
    """A withdrawn grant (403) stays a failed correction; the credential still works."""
    client, fake = github
    preview = client.get(_gh_url("security_md", "remediation-preview"))
    assert preview.status_code == 200
    fake.revoked = True
    r = client.post(_gh_url("security_md", "remediate"), json={"kind": "config_pr"})
    assert r.status_code == 502 and r.json()["detail"]["code"] == "correction_failed"
    assert conn_service.credential_status(_run(_row("acme"))) == "ok"
    assert _run(_credential_audits()) == []


def test_github_an_accepted_write_clears_the_refusal_end_to_end(github) -> None:
    client, fake = github
    fake.refuse_writes = True
    client.post(_gh_url("security_md", "remediate"), json={"kind": "config_pr"})
    assert conn_service.credential_status(_run(_row("acme"))) == "rejected"
    fake.refuse_writes = False  # e.g. the operator re-authorized the token at the provider
    r = client.post(_gh_url("security_md", "remediate"), json={"kind": "config_pr"})
    assert r.status_code == 200, r.text
    assert r.json()["outcome"] in ("pr_opened", "pr_reused")
    assert conn_service.credential_status(_run(_row("acme"))) == "ok"
    assert [label for _, label in _labels()] == [
        conn_service.CREDENTIAL_REJECTED_LABEL,
        conn_service.CREDENTIAL_RESTORED_LABEL,
    ]


def _app_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_github_a_refused_app_token_mint_on_a_write_is_a_rejected_credential(
    status: int,
) -> None:
    """An uninstalled, suspended or key-revoked App cannot mint the token a write needs."""
    conn = ProviderConnection(
        id="gh-app", label="gh:acme", provider_type="github", scope="org",
        auth_mode="GitHub App", has_credential=True, app_id="123", installation_id=42,
        owner="acme",
        granted_capabilities={Capability.open_pull_request, Capability.write_settings},
    )  # fmt: skip
    conn.token = _app_pem()
    request = CorrectionRequest(
        repo=Repo(id="api", connection_id="gh-app", default_branch="main"),
        check_id="dependabot_alerts",
        check_label="Dependabot alerts",
        kind=RemediationKind.settings_patch,
    )
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{GITHUB_API}/app/installations/42/access_tokens").mock(
            return_value=httpx.Response(status, json={"message": PROVIDER_BODY})
        )
        with pytest.raises(ProviderCredentialRejected) as caught:
            await GitHubAdapter().correct(conn, request)
        assert PROVIDER_BODY not in str(caught.value)
        with pytest.raises(ProviderCredentialRejected):
            await GitHubAdapter().plan_correction(conn, request)


# ===================================================================== 1c. Gitea
GITEA_TOKEN = "gitea-writes-SECRET-0123456789"


def _gitea_conn() -> ProviderConnection:
    return ProviderConnection(
        id="gt", label="gitea:acme", provider_type="gitea", scope="org",
        auth_mode="Scoped token", base_url="https://gitea.example.com", owner="acme",
        granted_capabilities={Capability.open_pull_request, Capability.read_files},
        has_credential=True, token=GITEA_TOKEN,
    )  # fmt: skip


def _gitea_request() -> CorrectionRequest:
    return CorrectionRequest(
        repo=Repo(id="hangar", connection_id="gt", default_branch="main"),
        check_id="license",
        check_label="LICENSE present",
        kind=RemediationKind.config_pr,
    )


@respx.mock(base_url=GITEA_API, assert_all_called=False)
async def test_gitea_a_401_on_a_write_is_a_rejected_credential(respx_mock) -> None:
    gitea = FakeGitea()
    gitea.refuse_writes = True
    gitea.install(respx_mock)
    with pytest.raises(ProviderCredentialRejected):
        await GiteaAdapter().correct(_gitea_conn(), _gitea_request())
    assert ("POST", "/branches") in gitea.requests and gitea.writes == []


@respx.mock(base_url=GITEA_API, assert_all_called=False)
async def test_gitea_a_401_on_a_preview_read_is_a_rejected_credential(respx_mock) -> None:
    gitea = FakeGitea()
    gitea.credential_refused = True
    gitea.install(respx_mock)
    with pytest.raises(ProviderCredentialRejected):
        await GiteaAdapter().plan_correction(_gitea_conn(), _gitea_request())


@respx.mock(base_url=GITEA_API, assert_all_called=False)
async def test_gitea_a_403_on_a_write_stays_a_plain_failure(respx_mock) -> None:
    gitea = FakeGitea()
    # Routed before the fake, so this write alone answers 403 (a token missing the scope).
    respx_mock.post(f"{GITEA_API}/repos/acme/hangar/branches").mock(
        return_value=httpx.Response(403, json={"message": "token does not have the scope"})
    )
    gitea.install(respx_mock)
    with pytest.raises(httpx.HTTPStatusError) as caught:
        await GiteaAdapter().correct(_gitea_conn(), _gitea_request())
    assert not isinstance(caught.value, ProviderCredentialRejected)


async def _seed_gitea() -> None:
    async with get_sessionmaker()() as s:
        s.add(
            ConnectionRow(
                id="gt", label="gitea:acme", provider_type="gitea", scope="org",
                auth_mode="pat", owner="acme", base_url="https://gitea.example.com",
                is_demo=False, granted_capabilities=["read_files", "open_pull_request",
                "deep_link"], credential_ciphertext=encrypt(GITEA_TOKEN),
                created_at=datetime.now(UTC),
            )
        )  # fmt: skip
        await s.flush()
        s.add(
            RepoRow(
                id="hangar", connection_id="gt", description="", default_branch="main",
                fails=["license"], unknowns=[], evaluated=EVALUATED,
                last_evaluated_at=datetime.now(UTC), alerts={}, pull_requests=[],
            )
        )  # fmt: skip
        await s.commit()


def test_gitea_a_refused_write_marks_the_connection_end_to_end(client: TestClient) -> None:
    _run(_seed_gitea())
    gitea = FakeGitea()
    gitea.refuse_writes = True
    url = "/api/v1/repos/gt/hangar/checks/license"
    with respx.mock(base_url=GITEA_API, assert_all_called=False) as mock:
        gitea.install(mock)
        r = client.post(f"{url}/remediate", json={"kind": "config_pr"})
        assert r.status_code == 502, r.text
        assert r.json()["detail"]["code"] == "credential_rejected"
        assert r.json()["detail"]["audit"]["outcome"] == "failed"
        _assert_no_secret(r.text, tokens=(GITEA_TOKEN,))
        assert conn_service.credential_status(_run(_row("gt"))) == "rejected"
        assert "remediation write" in _run(_credential_audits())[0].result

        gitea.refuse_writes = False
        r = client.post(f"{url}/remediate", json={"kind": "config_pr"})
        assert r.status_code == 200, r.text
    assert conn_service.credential_status(_run(_row("gt"))) == "ok"


# =========================================================== 2. bulk remediation
@pytest.fixture
def bulk(monkeypatch) -> Iterator[tuple[TestClient, dict[tuple[str, str], FakeGitHub]]]:
    from hangar.main import create_app

    monkeypatch.setattr(get_settings(), "bulk_writes", True)
    fakes = {
        (o, n): FakeGitHub(owner=o, name=n)
        for o, n in [("acme", "api"), ("acme", "svc"), ("beta", "api")]
    }
    with (
        respx.mock(base_url=GITHUB_API, assert_all_called=False) as mock,
        TestClient(create_app()) as client,
    ):
        for fake in fakes.values():
            fake.install(mock)
        _run(
            _seed_github("acme", "ghp_bulk_acme_SECRET_0123456789", ["api", "svc"], ["security_md"])
        )
        _run(_seed_github("beta", "ghp_bulk_beta_SECRET_0123456789", ["api"], ["security_md"]))
        yield client, fakes


def _wait(client: TestClient, run_id: str) -> dict:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        run_view = client.get(f"/api/v1/bulk-runs/{run_id}").json()
        if run_view["status"] not in ("running", "cancelling"):
            return run_view
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not finish")


def _by(run_view: dict) -> dict[tuple[str, str], dict]:
    return {(t["connection_id"], t["repo_id"]): t for t in run_view["targets"]}


def _plan_bulk(client: TestClient) -> dict:
    r = client.post(
        "/api/v1/checks/security_md/bulk-plans", json={"connection_ids": ["acme", "beta"]}
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_bulk_a_refused_write_fails_the_target_and_defers_the_connection(bulk) -> None:
    client, fakes = bulk
    plan = _plan_bulk(client)
    assert {k for k, t in _by(plan).items() if t["disposition"] == "included"} == {
        ("acme", "api"),
        ("acme", "svc"),
        ("beta", "api"),
    }
    # Revoked at the provider between planning and confirming.
    for key in (("acme", "api"), ("acme", "svc")):
        fakes[key].credential_refused = True
        fakes[key].requests.clear()

    assert client.post(f"/api/v1/bulk-runs/{plan['id']}/confirm").status_code == 202
    done = _wait(client, plan["id"])
    by = _by(done)
    acme = [by[("acme", "api")], by[("acme", "svc")]]
    # Never succeeded, never silently skipped: both fail with the credential named.
    assert [(t["state"], t["outcome"]) for t in acme] == [("failed", "credential_rejected")] * 2
    for t in acme:
        assert "refused this connection's credential" in t["detail"]
        _assert_no_secret(t["detail"] or "", tokens=("ghp_bulk_acme",))
    # Exactly one target reached the provider; the other was deferred unsent.
    attempted = [k for k in (("acme", "api"), ("acme", "svc")) if fakes[k].requests]
    assert len(attempted) == 1
    deferred = by[("acme", "svc")] if attempted == [("acme", "api")] else by[("acme", "api")]
    assert deferred["detail"].startswith("deferred: not attempted")
    assert deferred["audit_id"] is None  # nothing was attempted, so nothing is audited
    # The other connection is unaffected.
    assert (by[("beta", "api")]["state"], by[("beta", "api")]["outcome"]) == (
        "succeeded",
        "pr_opened",
    )
    assert done["summary"]["failed"] == 2 and done["can_retry"] is True
    assert conn_service.credential_status(_run(_row("acme"))) == "rejected"
    assert conn_service.credential_status(_run(_row("beta"))) == "ok"
    audits = _run(_credential_audits())
    assert [(a.actor, a.connection_label) for a in audits] == [("system", "gh:acme")]
    assert "remediation write" in audits[0].result

    # Once the provider accepts the credential again, a retry writes and clears the state.
    for key in (("acme", "api"), ("acme", "svc")):
        fakes[key].credential_refused = False
    assert client.post(f"/api/v1/bulk-runs/{plan['id']}/retry").status_code == 202
    by = _by(_wait(client, plan["id"]))
    assert {by[k]["outcome"] for k in (("acme", "api"), ("acme", "svc"))} == {"pr_opened"}
    assert conn_service.credential_status(_run(_row("acme"))) == "ok"
    assert [label for _, label in _labels()] == [
        conn_service.CREDENTIAL_REJECTED_LABEL,
        conn_service.CREDENTIAL_RESTORED_LABEL,
    ]


def test_bulk_a_refused_preview_excludes_the_connections_targets(bulk) -> None:
    client, fakes = bulk
    for key in (("acme", "api"), ("acme", "svc")):
        fakes[key].credential_refused = True
    plan = _plan_bulk(client)
    by = _by(plan)
    for key in (("acme", "api"), ("acme", "svc")):
        assert by[key]["disposition"] != "included"
        assert by[key]["exclusion_reason"] == "credential_rejected"
        assert "refused this connection's credential" in by[key]["detail"]
    # Only the first preview reached the provider; the rest of the connection was not asked.
    assert sum(1 for k in (("acme", "api"), ("acme", "svc")) if fakes[k].requests) == 1
    assert by[("beta", "api")]["disposition"] == "included"
    assert all(f.writes == [] for f in fakes.values())  # planning wrote nothing
    assert conn_service.credential_status(_run(_row("acme"))) == "rejected"
    assert "remediation preview" in _run(_credential_audits())[0].result


def test_bulk_a_refusal_of_a_replaced_credential_is_not_recorded(bulk, monkeypatch) -> None:
    """The bulk path uses the same race guard: the operator replaced the credential while a
    target's write was in flight, so its refusal is not about the new one."""
    import hangar.services.fleet_remediation as fleet

    client, _fakes = bulk

    class ReplacedThenRefused(RefusingProvider):
        async def correct(self, connection, request):
            if connection.id == "acme":
                async with get_sessionmaker()() as s:
                    await conn_service.replace_credential(s, "acme", credential=NEW_TOKEN)
                raise REFUSED
            return await super().correct(connection, request)

    provider = ReplacedThenRefused()
    monkeypatch.setattr(fleet, "provider_for", lambda connection: provider)
    plan = _plan_bulk(client)
    assert client.post(f"/api/v1/bulk-runs/{plan['id']}/confirm").status_code == 202
    by = _by(_wait(client, plan["id"]))
    outcomes = [by[k]["outcome"] for k in (("acme", "api"), ("acme", "svc"))]
    assert sorted(outcomes) == ["credential_rejected"] * 2  # the targets' outcome stays honest
    row = _run(_row("acme"))
    assert row.credential_rejected_at is None  # the NEW credential was refused by nobody
    assert _run(_credential_audits()) == []


async def _target_rows(run_id: str) -> list[BulkTargetRow]:
    async with get_sessionmaker()() as s:
        rows = await s.execute(select(BulkTargetRow).where(BulkTargetRow.run_id == run_id))
        return list(rows.scalars())


# ====================================================== 3. agent fix PR (spec 012)
AGENT_TOKEN = "ghp_agent_writes_SECRET_0123456789"


@pytest.fixture
def agent_world(monkeypatch) -> Iterator[tuple[TestClient, FakeGitHub]]:
    fake = FakeGitHub(owner="acme", name="api")
    with (
        respx.mock(base_url=GITHUB_API, assert_all_called=False) as mock,
        agent_app(monkeypatch, HANGAR_AGENT_FIX_PR="true") as client,
    ):
        fake.install(mock)
        run(_seed_github("acme", AGENT_TOKEN, ["api"], ["security_md"]))

        async def observe() -> None:
            async with get_sessionmaker()() as s:
                repo = await s.get(RepoRow, ("api", "acme"))
                assert repo is not None
                repo.observed_revision = fake.base_sha
                await s.commit()

        run(observe())
        yield client, fake


def _agent_token(client: TestClient) -> str:
    token, _ = issue(
        client,
        ["acme"],
        scopes=["findings:read", "fix:pr"],
        repos=[{"connection_id": "acme", "repo_id": "api"}],
        days=7,
    )
    return token


def _agent_plan(client: TestClient, token: str) -> dict:
    ev = client.get("/api/v1/agent/repos/acme/api/findings", headers=bearer(token))
    assert ev.status_code == 200, ev.text
    r = client.get(
        "/api/v1/agent/repos/acme/api/checks/security_md/plan",
        params={"evaluation_id": ev.json()["evaluation_id"]},
        headers=bearer(token),
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_agent_a_refused_fix_plan_preview_names_the_credential(agent_world) -> None:
    client, fake = agent_world
    token = _agent_token(client)
    fake.credential_refused = True
    plan = _agent_plan(client, token)
    assert plan["plan_id"] is None
    assert plan["plan_id_unavailable_reason"].startswith("credential_rejected:")
    _assert_no_secret(str(plan), tokens=(AGENT_TOKEN,))
    assert conn_service.credential_status(_run(_row("acme"))) == "rejected"
    whoami = client.get("/api/v1/agent/whoami", headers=bearer(token)).json()
    assert whoami["connections"][0]["credential_status"] == "rejected"


def test_agent_a_refused_fix_pr_write_names_the_credential(agent_world) -> None:
    client, fake = agent_world
    token = _agent_token(client)
    plan = _agent_plan(client, token)
    assert plan["plan_id"], plan["plan_id_unavailable_reason"]
    fake.refuse_writes = True
    r = client.post(
        "/api/v1/agent/repos/acme/api/checks/security_md/fix-pr",
        json={"plan_id": plan["plan_id"]},
        headers=bearer(token),
    )
    assert r.status_code == 502, r.text
    assert r.json()["detail"]["code"] == "credential_rejected"
    _assert_no_secret(r.text, tokens=(AGENT_TOKEN,))
    assert fake.writes == []
    assert conn_service.credential_status(_run(_row("acme"))) == "rejected"

    async def requests() -> list[AgentFixRequestRow]:
        async with get_sessionmaker()() as s:
            return list((await s.execute(select(AgentFixRequestRow))).scalars())

    (rec,) = run(requests())
    assert rec.status == "failed" and rec.audit_id is not None
