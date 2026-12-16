"""Spec 013 — first fleet connection: least privilege, defined interruptions, predictable
selection, named credential rejection. Each test is the regression for a grounded defect
(spec.md §Clarifications D1–D9) or an acceptance scenario.

The App flow runs through the real routes with respx standing in for GitHub (as in
``test_github_app_flow``); discovery and rejection run the real adapters under respx; the
selection-on-schedule tests drive the production ``SyncService`` with a scripted provider.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from sqlalchemy import func, select

import hangar.services.sync as sync_mod
from hangar.domain.models import Capability, ProviderConnection, SyncReason
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AuditRow, ConnectionRow, RemediationRow
from hangar.providers.base import ProviderCredentialRejected
from hangar.providers.gitea.adapter import GiteaAdapter
from hangar.providers.github.adapter import GitHubAdapter
from hangar.providers.github.permissions import manifest_permissions
from hangar.services.sync import SyncService
from tests.integration import test_github_app_flow as flow
from tests.integration.sync_fakes import (
    FakeProvider,
    add_live_connection,
    connection_row,
    put_remediation,
    put_repo,
    repo_names,
)
from tests.integration.test_github_app_flow import (
    WRITABLE_PERMS,
    _card,
    _manifest_from_form,
    _state_from,
    _stub_conversion,
    _stub_installation,
)

# The App-flow fixtures, shared with test_github_app_flow (same session-cookie setup).
gh_client = flow.gh_client
app_pem = flow.app_pem

API = "https://api.github.com"
READ_ONLY_PERMS = manifest_permissions(False)


def _new(client, *, writable: bool | None = None, base_url: str = "https://github.com"):
    params = {"base_url": base_url}
    if writable is not None:
        params["writable"] = "true" if writable else "false"
    return client.get("/api/v1/providers/github/app/new", params=params, follow_redirects=False)


def _create_and_get_install_state(
    client,
    router,
    pem: str,
    *,
    writable: bool | None = None,
    api: str = API,
    base_url: str = "https://github.com",
) -> str:
    r = _new(client, writable=writable, base_url=base_url)
    if r.status_code == 303:  # App already registered for this host → straight to install
        return _state_from(r.headers["location"])
    _stub_conversion(router, api, "code", pem)
    r = client.get(
        "/api/v1/providers/github/app/created",
        params={"code": "code", "state": _state_from(r.text)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    return _state_from(r.headers["location"])


def _installed(client, **params):
    return client.get(
        "/api/v1/providers/github/app/installed", params=params, follow_redirects=False
    )


def _query(resp: httpx.Response) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlparse(resp.headers["location"]).query).items()}


def _connections(client) -> list[dict]:
    """Live connections only (the test app seeds labeled demo fixtures alongside)."""
    return [c for c in client.get("/api/v1/providers").json()["connections"] if not c["demo"]]


def _identity(cards: list[dict]) -> list[tuple]:
    return [(c["id"], c["repo_allowlist"], c["writes"], c["capabilities"]) for c in cards]


# ------------------------------------------------------------------ D1–D3 least privilege
def test_one_click_defaults_to_read_only_manifest(gh_client) -> None:
    perms = _manifest_from_form(_new(gh_client).text)["default_permissions"]
    assert "write" not in perms.values()
    # D2: the read checks' signals are all requested.
    for name in (
        "metadata",
        "contents",
        "administration",
        "actions",
        "pull_requests",
        "security_events",
        "vulnerability_alerts",
        "members",
    ):
        assert perms[name] == "read", name


def test_writable_manifest_adds_exactly_the_write_grants(gh_client) -> None:
    perms = _manifest_from_form(_new(gh_client, writable=True).text)["default_permissions"]
    writes = {k for k, v in perms.items() if v == "write"}
    assert writes == {"contents", "pull_requests", "administration"}  # D3: settings fixes
    assert set(perms) == set(READ_ONLY_PERMS)  # nothing beyond the read set's names


def test_read_only_connection_shows_unavailable_capabilities(gh_client, app_pem) -> None:
    with respx.mock(assert_all_called=False) as router:
        state = _create_and_get_install_state(gh_client, router, app_pem)
        _stub_installation(
            router, API, 42, selection="all", owner="acme", permissions=READ_ONLY_PERMS
        )
        r = _installed(gh_client, installation_id=42, setup_action="install", state=state)
    card = _card(gh_client, _query(r)["connected"])
    assert card["writes"] is False
    assert Capability.open_pull_request.value not in card["capabilities"]
    missing = {u["capability"]: u["needs"] for u in card["unavailable_capabilities"]}
    assert set(missing) == {"open_pull_request", "write_settings"}
    assert "contents: write" in missing["open_pull_request"]
    assert "administration: write" in missing["write_settings"]
    assert card["connection_path"] == "github-app"
    assert card["path_verified_live"] is False


def test_writable_connect_on_a_read_only_installation_claims_no_write(gh_client, app_pem) -> None:
    """Reusing an App created read-only: the operator ticked Writable, but the installation
    cannot write, so the connection must not claim it (honest state)."""
    with respx.mock(assert_all_called=False) as router:
        state = _create_and_get_install_state(gh_client, router, app_pem, writable=True)
        _stub_installation(
            router, API, 42, selection="all", owner="acme", permissions=READ_ONLY_PERMS
        )
        r = _installed(gh_client, installation_id=42, state=state)
    assert _card(gh_client, _query(r)["connected"])["writes"] is False


def test_writable_connect_grants_write_tiers_the_installation_backs(gh_client, app_pem) -> None:
    with respx.mock(assert_all_called=False) as router:
        state = _create_and_get_install_state(gh_client, router, app_pem, writable=True)
        perms = {**WRITABLE_PERMS, "administration": "read"}  # PR writes only
        _stub_installation(router, API, 42, selection="all", owner="acme", permissions=perms)
        r = _installed(gh_client, installation_id=42, state=state)
    card = _card(gh_client, _query(r)["connected"])
    assert "open_pull_request" in card["capabilities"]
    assert "write_settings" not in card["capabilities"]


# ------------------------------------------------------------- D7 interrupted / repeated
def test_install_request_awaiting_approval_creates_nothing(gh_client, app_pem) -> None:
    with respx.mock(assert_all_called=False) as router:
        state = _create_and_get_install_state(gh_client, router, app_pem)
        r = _installed(gh_client, setup_action="request", state=state)
    assert r.status_code == 303
    assert _query(r) == {"connect_status": "approval_pending"}
    assert _connections(gh_client) == []


def test_return_without_installation_id_is_incomplete(gh_client, app_pem) -> None:
    with respx.mock(assert_all_called=False) as router:
        state = _create_and_get_install_state(gh_client, router, app_pem)
        r = _installed(gh_client, setup_action="install", state=state)
    assert _query(r) == {"connect_error": "installation_incomplete"}
    assert _connections(gh_client) == []


def test_cancelled_flow_restarts_cleanly_and_reuses_the_app(gh_client, app_pem) -> None:
    """Cancel on GitHub = never return. A fresh start replaces the stale state; the old
    state no longer works; the already-created App is reused (no second manifest)."""
    with respx.mock(assert_all_called=False) as router:
        stale = _create_and_get_install_state(gh_client, router, app_pem)
        fresh = _create_and_get_install_state(gh_client, router, app_pem)
        assert fresh != stale
        _stub_installation(router, API, 42, selection="all", owner="acme")
        assert _installed(gh_client, installation_id=42, state=stale).status_code == 400
        assert _installed(gh_client, installation_id=42, state=fresh).status_code == 303
    assert len(_connections(gh_client)) == 1


def test_reconnect_updates_the_same_connection_in_place(gh_client, app_pem) -> None:
    with respx.mock(assert_all_called=False) as router:
        state = _create_and_get_install_state(gh_client, router, app_pem)
        _stub_installation(router, API, 42, selection="all", owner="acme")
        first = _query(_installed(gh_client, installation_id=42, state=state))["connected"]
        gh_client.put(f"/api/v1/providers/{first}/repos", json={"repos": ["api"]})

        # Uninstalled and installed again on GitHub → a new installation id, same org.
        state = _create_and_get_install_state(gh_client, router, app_pem)
        _stub_installation(router, API, 99, selection="all", owner="ACME")
        r = _installed(gh_client, installation_id=99, state=state)
    q = _query(r)
    assert q == {"connected": first, "connect_status": "reconnected"}
    cards = _connections(gh_client)
    assert len(cards) == 1
    assert cards[0]["repo_allowlist"] == ["api"]  # the operator's selection is kept


async def _installation_id(cid: str) -> int | None:
    return (await connection_row(cid)).installation_id


def test_selection_change_on_github_only_resyncs(gh_client, app_pem) -> None:
    with respx.mock(assert_all_called=False) as router:
        state = _create_and_get_install_state(gh_client, router, app_pem)
        _stub_installation(router, API, 42, selection="all", owner="acme")
        cid = _query(_installed(gh_client, installation_id=42, state=state))["connected"]
    before = _connections(gh_client)

    # GitHub's own redirect after an operator edits the selection: no Hangar state.
    r = _installed(gh_client, installation_id=42, setup_action="update")
    assert r.status_code == 303
    assert _query(r) == {"connect_status": "selection_updated", "connection": cid}
    assert _identity(_connections(gh_client)) == _identity(before)  # nothing created/changed

    # An installation Hangar does not hold is refused, as any stateless return.
    assert _installed(gh_client, installation_id=7, setup_action="update").status_code == 400
    assert _installed(gh_client, installation_id=42, setup_action="install").status_code == 400


# ----------------------------------------------------------------------- D6 unique ids
def test_same_owner_on_two_hosts_gets_two_connections(client) -> None:
    body = {
        "provider_type": "github",
        "label": "gh:acme",
        "scope": "org · acme",
        "credential": "ghp_x",
    }
    a = client.post("/api/v1/providers", json=body)
    b = client.post("/api/v1/providers", json={**body, "base_url": "https://ghe.example.com"})
    assert a.status_code == 201 and b.status_code == 201
    assert a.json()["id"] != b.json()["id"]
    assert a.json()["connection_path"] == "github-pat"
    assert b.json()["connection_path"] == "github-ghes"
    dr = client.post("/api/v1/providers", json={**body, "base_url": "https://acme.ghe.com"})
    assert dr.status_code == 201 and dr.json()["connection_path"] == "github-ghec-dr"


def test_qualification_table_is_served_and_nothing_claims_a_live_run(client) -> None:
    paths = client.get("/api/v1/providers").json()["connection_paths"]
    assert {p["id"] for p in paths} == {
        "github-app",
        "github-byo-app",
        "github-pat",
        "github-ghes",
        "github-ghec-dr",
        "gitea-1.24",
    }
    assert all(p["live_verified"] is False for p in paths)
    assert all(p["hermetic_tests"] for p in paths)


# ----------------------------------------------------------- D5 installation discovery
def _app_conn() -> ProviderConnection:
    return ProviderConnection(
        id="gh-app",
        label="gh:acme",
        provider_type="github",
        scope="org",
        auth_mode="GitHub App",
        has_credential=True,
        app_id="123",
        installation_id=42,
        owner="acme",
    )


@pytest.fixture
def app_conn(app_pem) -> ProviderConnection:
    conn = _app_conn()
    conn.token = app_pem
    return conn


def _mint(router: respx.MockRouter, status: int = 201) -> respx.Route:
    body = (
        {"token": "ghs_t", "expires_at": "2099-01-01T00:00:00Z"}
        if status == 201
        else {"message": "Not Found"}
    )
    return router.post(f"{API}/app/installations/42/access_tokens").mock(
        return_value=httpx.Response(status, json=body)
    )


async def test_app_discovery_lists_the_installation_grant(app_conn) -> None:
    adapter = GitHubAdapter()
    with respx.mock(assert_all_called=False) as router:
        _mint(router)
        orgs = router.get(f"{API}/orgs/acme/repos").mock(return_value=httpx.Response(200, json=[]))
        inst = router.get(f"{API}/installation/repositories")
        inst.mock(
            return_value=httpx.Response(
                200,
                json={
                    "total_count": 1,
                    "repositories": [{"name": "api", "id": 1, "private": True}],
                },
            )
        )
        first = await adapter.discover_repos(app_conn)
        # A repo granted to the installation later appears on the next discovery.
        inst.mock(
            return_value=httpx.Response(
                200,
                json={
                    "total_count": 2,
                    "repositories": [{"name": "api", "id": 1}, {"name": "docs", "id": 2}],
                },
            )
        )
        adapter._listing_pages.clear()  # no ETag in the stub: a fresh read either way
        second = await adapter.discover_repos(app_conn)
    assert [r.name for r in first.repos] == ["api"] and first.complete
    assert first.repos[0].private is True
    assert [r.name for r in second.repos] == ["api", "docs"] and second.complete
    assert not orgs.called  # public org repos the App was not granted are never listed


# ------------------------------------------------------------- D8 credential rejection
async def test_uninstalled_app_is_credential_rejected_not_empty(app_conn) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mint(router, 404)
        with pytest.raises(ProviderCredentialRejected):
            await GitHubAdapter().discover_repos(app_conn)


async def test_suspended_installation_is_credential_rejected(app_conn) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mint(router, 403)
        with pytest.raises(ProviderCredentialRejected):
            await GitHubAdapter().discover_repos(app_conn)


async def test_github_401_is_credential_rejected() -> None:
    conn = ProviderConnection(
        id="p",
        label="gh:acme",
        provider_type="github",
        scope="org",
        auth_mode="PAT",
        has_credential=True,
        owner="acme",
        token="bad",
    )
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/orgs/acme/repos").mock(
            return_value=httpx.Response(401, json={"message": "Bad credentials"})
        )
        with pytest.raises(ProviderCredentialRejected):
            await GitHubAdapter().discover_repos(conn)


async def test_github_403_on_a_repo_resource_stays_unknown_not_rejected() -> None:
    """A 403 on one listing endpoint is not the credential (regression guard)."""
    conn = ProviderConnection(
        id="p",
        label="gh:acme",
        provider_type="github",
        scope="org",
        auth_mode="PAT",
        has_credential=True,
        owner="acme",
        token="t",
    )
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/orgs/acme/repos").mock(return_value=httpx.Response(403, json={}))
        router.get(f"{API}/users/acme/repos").mock(
            return_value=httpx.Response(200, json=[{"name": "pub", "id": 1}])
        )
        d = await GitHubAdapter().discover_repos(conn)
    assert [r.name for r in d.repos] == ["pub"] and d.complete is False


async def test_gitea_401_is_credential_rejected() -> None:
    conn = ProviderConnection(
        id="g",
        label="gitea:acme",
        provider_type="gitea",
        scope="org",
        auth_mode="token",
        has_credential=True,
        owner="acme",
        base_url="https://gitea.example.com",
        token="expired",
    )
    with respx.mock(assert_all_called=False) as router:
        router.get("https://gitea.example.com/api/v1/orgs/acme/repos").mock(
            return_value=httpx.Response(401, json={"message": "token is required"})
        )
        with pytest.raises(ProviderCredentialRejected):
            await GiteaAdapter().discover_repos(conn)


@pytest.fixture
def fake(monkeypatch) -> FakeProvider:
    provider = FakeProvider()
    monkeypatch.setattr(sync_mod, "provider_for", lambda conn: provider)
    return provider


async def test_rejected_credential_keeps_last_good_snapshots_and_names_it(fake) -> None:
    cid = await add_live_connection()
    fake.set_repos("api")
    await SyncService(get_sessionmaker()).sync_connection(cid)
    assert await repo_names(cid) == {"api"}
    good = (await connection_row(cid)).last_sync_at

    fake.discover_error = ProviderCredentialRejected("GitHub rejected the credential (401)")
    await SyncService(get_sessionmaker()).sync_connection(cid)

    row = await connection_row(cid)
    assert row.last_attempt["reason"] == SyncReason.credential_rejected.value
    assert row.last_attempt["outcome"] == "failed"
    assert row.last_sync_at == good  # the last success is not advanced
    assert await repo_names(cid) == {"api"}  # last good snapshot served, nothing pruned
    assert row.is_demo is False  # never swapped for a simulator (FR-025)


# ---------------------------------------------- selection on schedule (FR-010–FR-012)
async def _select(cid: str, repos: list[str] | None) -> None:
    from hangar.services import connections as conn_service

    async with get_sessionmaker()() as s:
        await conn_service.set_repo_allowlist(s, cid, repos)


@pytest.mark.parametrize(
    ("selection", "first", "after_new_repo"),
    [
        (None, {"api", "web"}, {"api", "web", "docs"}),  # all: a newly eligible repo appears
        (["api"], {"api"}, {"api"}),  # subset: fixed
        ([], set(), set()),  # none: nothing watched or polled
    ],
)
async def test_selection_is_predictable_across_syncs(fake, selection, first, after_new_repo):
    cid = await add_live_connection()
    await _select(cid, selection)
    fake.set_repos("api", "web")
    await SyncService(get_sessionmaker()).sync_connection(cid, trigger="scheduled")
    assert await repo_names(cid) == first
    fake.set_repos("api", "web", "docs")  # created on the provider between polls
    fake.interrogated.clear()
    await SyncService(get_sessionmaker()).sync_connection(cid, trigger="scheduled")
    assert await repo_names(cid) == after_new_repo
    if selection == []:
        assert fake.interrogated == []  # none means not polled at all


# ------------------------------ D9 deselection / revocation: targets go, audit stays
async def _audit_count() -> int:
    async with get_sessionmaker()() as s:
        return int((await s.execute(select(func.count()).select_from(AuditRow))).scalar_one())


async def test_deselection_drops_overlay_keeps_audit_and_other_connection(fake) -> None:
    from hangar.services.audit import record_correction

    cid = await add_live_connection("gh:acme", "acme")
    other = await add_live_connection("gh:acme", "acme")  # same label → distinct id (D6)
    assert other != cid
    for c in (cid, other):
        await put_repo(c, "api")
        await put_remediation(c, "api")
    async with get_sessionmaker()() as s:
        await record_correction(
            s,
            actor="op",
            connection_label="gh:acme",
            repo_id="api",
            check_label="License",
            result="PR opened",
        )
    audit_before = await _audit_count()

    await _select(cid, [])  # deselect everything on ONE connection
    async with get_sessionmaker()() as s:
        from hangar.persistence import repositories as repo_store

        await repo_store.prune_repos_outside_allowlist(s, cid, [])
        assert (
            await s.get(
                RemediationRow, {"connection_id": cid, "repo_id": "api", "check_id": "license"}
            )
            is None
        )
        assert (
            await s.get(
                RemediationRow, {"connection_id": other, "repo_id": "api", "check_id": "license"}
            )
            is not None
        )
    assert await repo_names(cid) == set()
    assert await repo_names(other) == {"api"}
    assert await _audit_count() == audit_before


def test_deselected_repo_is_not_a_write_target(client) -> None:
    assert client.get("/api/v1/repos/gh-main/hola").status_code == 200
    client.put("/api/v1/providers/gh-main/repos", json={"repos": ["hangar"]})
    assert client.get("/api/v1/repos/gh-main/hola").status_code == 404
    r = client.post(
        "/api/v1/repos/gh-main/hola/checks/two_fa/remediate", json={"kind": "deep_link"}
    )
    assert r.status_code == 404
    pre = client.get("/api/v1/repos/gh-main/hola/checks/two_fa/remediation-preview")
    assert pre.status_code == 404


async def test_removal_keeps_audit(client) -> None:
    before = await _audit_count()
    async with get_sessionmaker()() as s:
        n = (await s.execute(select(func.count()).select_from(ConnectionRow))).scalar_one()
    assert client.delete("/api/v1/providers/gh-labs").status_code == 200
    async with get_sessionmaker()() as s:
        assert (
            await s.execute(select(func.count()).select_from(ConnectionRow))
        ).scalar_one() == n - 1
    assert await _audit_count() >= before
