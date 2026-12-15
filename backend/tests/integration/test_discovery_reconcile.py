"""Spec 006 US2 — authoritative discovery and reconciliation, never pruning on a partial listing.

Adapter half (respx): GitHub and Gitea page through the whole listing (regression: one page
of 100 / 50), a revalidated 304 page stays authoritative, and a failed page, the cap, a
forbidden org listing or a missing owner are never authoritative. Sync half (real DB):
deleted repos leave, archived repos leave, renamed repos keep their snapshot and remediation
state, and nothing is pruned from a partial listing — scoped to one connection.
"""

from __future__ import annotations

import httpx
import pytest
import respx

import hangar.services.sync as sync_mod
from hangar.config import get_settings
from hangar.domain.models import Capability, ProviderConnection
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import RemediationRow
from hangar.providers.base import DiscoveredRepo, ProviderRateLimited
from hangar.providers.gitea.adapter import GiteaAdapter
from hangar.providers.github.adapter import GitHubAdapter
from hangar.services.sync import SyncService
from tests.integration.sync_fakes import (
    FakeProvider,
    add_live_connection,
    connection_row,
    put_remediation,
    put_repo,
    repo_names,
    repo_row,
)

API = "https://api.github.com"
GITEA = "https://gitea.example.com"
GITEA_API = f"{GITEA}/api/v1"


def _gh_conn() -> ProviderConnection:
    return ProviderConnection(
        id="gh-pat",
        label="gh:acme",
        provider_type="github",
        scope="org",
        auth_mode="PAT",
        granted_capabilities={Capability.read_files},
        has_credential=True,
        token="ghp_pat",
    )


def _gitea_conn() -> ProviderConnection:
    return ProviderConnection(
        id="gt",
        label="gitea:acme",
        provider_type="gitea",
        scope="org",
        auth_mode="token",
        base_url=GITEA,
        has_credential=True,
        token="pat",
    )


def _objs(start: int, n: int, **extra: object) -> list[dict]:
    return [{"name": f"r{i}", "id": 1000 + i, **extra} for i in range(start, start + n)]


def _paged(pages: dict[int, httpx.Response]):
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        return pages.get(page, httpx.Response(200, json=[]))

    return handler


# ----------------------------------------------------------------- GitHub discovery
@respx.mock(base_url=API, assert_all_called=False)
async def test_github_discovers_every_page_regression(respx_mock) -> None:
    # Was: one page, per_page=100 — a 250-repo org showed 100.
    respx_mock.get(f"{API}/orgs/acme/repos").mock(
        side_effect=_paged(
            {
                1: httpx.Response(200, json=_objs(0, 100)),
                2: httpx.Response(200, json=_objs(100, 100)),
                3: httpx.Response(200, json=_objs(200, 50, archived=True)),
            }
        )
    )
    d = await GitHubAdapter().discover_repos(_gh_conn())
    assert d.complete is True
    assert len(d.repos) == 250
    assert d.repos[0] == DiscoveredRepo(name="r0", provider_id="1000", archived=False)
    assert all(r.archived for r in d.repos[200:])


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_failed_later_page_is_partial_not_an_error(respx_mock) -> None:
    respx_mock.get(f"{API}/orgs/acme/repos").mock(
        side_effect=_paged(
            {
                1: httpx.Response(200, json=_objs(0, 100)),
                2: httpx.Response(502, json={"message": "Bad Gateway"}),
            }
        )
    )
    d = await GitHubAdapter().discover_repos(_gh_conn())
    assert d.complete is False and len(d.repos) == 100


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_cap_makes_the_listing_partial(respx_mock, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "discovery_max_repos", 150)
    respx_mock.get(f"{API}/orgs/acme/repos").mock(
        side_effect=_paged(
            {
                1: httpx.Response(200, json=_objs(0, 100)),
                2: httpx.Response(200, json=_objs(100, 100)),
                3: httpx.Response(200, json=_objs(200, 10)),
            }
        )
    )
    d = await GitHubAdapter().discover_repos(_gh_conn())
    assert d.complete is False and len(d.repos) == 150


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_revalidated_listing_page_is_reused_and_authoritative(respx_mock) -> None:
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("If-None-Match"))
        if request.headers.get("If-None-Match") == '"L1"':
            return httpx.Response(304, headers={"ETag": '"L1"'})
        return httpx.Response(200, headers={"ETag": '"L1"'}, json=_objs(0, 3))

    respx_mock.get(f"{API}/orgs/acme/repos").mock(side_effect=handler)
    adapter = GitHubAdapter()
    first = await adapter.discover_repos(_gh_conn())
    second = await adapter.discover_repos(_gh_conn())
    assert seen == [None, '"L1"']  # the second listing was a conditional request
    assert second.complete is True and second.repos == first.repos
    # Only the fields discovery reads are kept in memory (a full repo object is several KB).
    cached = next(iter(adapter._listing_pages.values()))[1]
    assert all(set(item) == {"name", "id", "archived", "private"} for item in cached)


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_forbidden_org_falls_back_but_is_not_authoritative(respx_mock) -> None:
    # /users/{org}/repos answers with PUBLIC repos only: pruning on it would drop every
    # private repo after one transient 403.
    respx_mock.get(f"{API}/orgs/acme/repos").mock(return_value=httpx.Response(403, json={}))
    respx_mock.get(f"{API}/users/acme/repos").mock(
        return_value=httpx.Response(200, json=_objs(0, 2))
    )
    d = await GitHubAdapter().discover_repos(_gh_conn())
    assert [r.name for r in d.repos] == ["r0", "r1"] and d.complete is False


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_user_owner_listing_is_authoritative(respx_mock) -> None:
    respx_mock.get(f"{API}/orgs/acme/repos").mock(return_value=httpx.Response(404, json={}))
    respx_mock.get(f"{API}/users/acme/repos").mock(
        return_value=httpx.Response(200, json=_objs(0, 2))
    )
    assert (await GitHubAdapter().discover_repos(_gh_conn())).complete is True


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_missing_owner_is_empty_and_never_authoritative(respx_mock) -> None:
    respx_mock.get(f"{API}/orgs/acme/repos").mock(return_value=httpx.Response(404, json={}))
    respx_mock.get(f"{API}/users/acme/repos").mock(return_value=httpx.Response(404, json={}))
    d = await GitHubAdapter().discover_repos(_gh_conn())
    assert d.repos == [] and d.complete is False


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_rate_limited_listing_raises_not_forbidden(respx_mock) -> None:
    respx_mock.get(f"{API}/orgs/acme/repos").mock(
        return_value=httpx.Response(
            403,
            headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "4102444800"},
            json={"message": "API rate limit exceeded"},
        )
    )
    with pytest.raises(ProviderRateLimited):
        await GitHubAdapter().discover_repos(_gh_conn())


# ------------------------------------------------------------------ Gitea discovery
@respx.mock(base_url=GITEA_API, assert_all_called=False)
async def test_gitea_discovers_every_page_regression(respx_mock) -> None:
    # Was: one page, limit=50.
    respx_mock.get(f"{GITEA_API}/orgs/acme/repos").mock(
        side_effect=_paged(
            {
                1: httpx.Response(200, json=_objs(0, 50)),
                2: httpx.Response(200, json=_objs(50, 50)),
                3: httpx.Response(200, json=_objs(100, 7)),
            }
        )
    )
    d = await GiteaAdapter().discover_repos(_gitea_conn())
    assert d.complete is True and len(d.repos) == 107
    assert d.repos[0].provider_id == "1000"


@respx.mock(base_url=GITEA_API, assert_all_called=False)
async def test_gitea_rate_limit_raises(respx_mock) -> None:
    respx_mock.get(f"{GITEA_API}/orgs/acme/repos").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "30"})
    )
    with pytest.raises(ProviderRateLimited) as exc:
        await GiteaAdapter().discover_repos(_gitea_conn())
    assert exc.value.retry_after_seconds == 30


# --------------------------------------------------------------- sync reconciliation
@pytest.fixture
def fake(monkeypatch) -> FakeProvider:
    provider = FakeProvider()
    monkeypatch.setattr(sync_mod, "provider_for", lambda conn: provider)
    return provider


async def test_complete_listing_prunes_deleted_repos_only_on_that_connection(fake) -> None:
    cid = await add_live_connection("gh:acme", "acme")
    other = await add_live_connection("gh:other", "other")
    for name in ("keep", "gone"):
        await put_repo(cid, name)
    await put_repo(other, "gone")  # same name on another connection
    await put_remediation(cid, "gone")
    fake.set_repos("keep")

    await SyncService(get_sessionmaker()).sync_connection(cid)

    assert await repo_names(cid) == {"keep"}
    assert await repo_names(other) == {"gone"}  # never touched
    assert (await connection_row(cid)).last_attempt["pruned"] == 1
    async with get_sessionmaker()() as s:
        assert (
            await s.get(
                RemediationRow, {"connection_id": cid, "repo_id": "gone", "check_id": "license"}
            )
            is None
        )


@pytest.mark.parametrize("how", ["incomplete", "discovery_fails", "rate_limited"])
async def test_partial_or_failed_listing_never_prunes(fake, how) -> None:
    cid = await add_live_connection()
    for name in ("a", "b", "c"):
        await put_repo(cid, name)
    fake.set_repos("a")  # b and c are missing from what we got
    if how == "incomplete":
        fake.complete = False
    elif how == "discovery_fails":
        fake.discover_error = RuntimeError("page 2 failed")
    else:
        fake.discover_error = ProviderRateLimited("quota", 60)

    await SyncService(get_sessionmaker()).sync_connection(cid)

    assert await repo_names(cid) == {"a", "b", "c"}
    attempt = (await connection_row(cid)).last_attempt
    assert attempt["pruned"] == 0
    if how == "incomplete":
        assert (attempt["outcome"], attempt["reason"]) == ("partial", "listing_incomplete")


async def test_archived_repo_leaves_the_fleet_and_is_not_interrogated(fake) -> None:
    cid = await add_live_connection()
    await put_repo(cid, "live")
    await put_repo(cid, "old")
    fake.set_repos("live", "old", archived=("old",))

    await SyncService(get_sessionmaker()).sync_connection(cid)

    assert await repo_names(cid) == {"live"}
    assert fake.interrogated == ["live"]
    assert (await connection_row(cid)).last_attempt["listed"] == 1


async def test_rename_keeps_snapshot_and_remediation_state(fake) -> None:
    cid = await add_live_connection()
    await put_repo(cid, "old-name", provider_repo_id="id-new-name", open_prs=4)
    await put_remediation(cid, "old-name")
    fake.set_repos("new-name")  # same provider id (id-new-name), new name
    fake.behavior["new-name"] = "error"  # even if the first read of the new name fails…

    await SyncService(get_sessionmaker()).sync_connection(cid)

    assert await repo_names(cid) == {"new-name"}
    moved = await repo_row(cid, "new-name")
    assert moved is not None and moved.open_prs == 4  # …the snapshot moved, not dropped
    async with get_sessionmaker()() as s:
        rem = await s.get(
            RemediationRow, {"connection_id": cid, "repo_id": "new-name", "check_id": "license"}
        )
        assert rem is not None and rem.state == "pending"
    assert (await connection_row(cid)).last_attempt["renamed"] == 1


async def test_rename_is_not_applied_from_a_partial_listing(fake) -> None:
    cid = await add_live_connection()
    await put_repo(cid, "old-name", provider_repo_id="id-new-name")
    fake.set_repos("new-name")
    fake.complete = False

    await SyncService(get_sessionmaker()).sync_connection(cid)

    assert await repo_names(cid) == {"old-name", "new-name"}


async def test_empty_complete_listing_prunes_everything_for_a_live_connection(fake) -> None:
    cid = await add_live_connection()
    await put_repo(cid, "a")
    fake.set_repos()

    await SyncService(get_sessionmaker()).sync_connection(cid)

    assert await repo_names(cid) == set()
    assert (await connection_row(cid)).last_attempt["outcome"] == "ok"


def test_demo_connection_prunes_nothing_and_records_no_fresh_observation(client) -> None:
    # Seeded demo fixtures: their discovery is never authoritative, and syncing one must not
    # present a fixture as a fresh observation.
    before = client.get("/api/v1/providers").json()["connections"]
    demo = next(c for c in before if c["demo"])
    svc = client.app.state.sync
    assert client.portal.call(svc.sync_connection, demo["id"]) == 0
    after = next(
        c for c in client.get("/api/v1/providers").json()["connections"] if c["id"] == demo["id"]
    )
    assert after["repos"] == demo["repos"]
    assert after["last_sync_at"] == demo["last_sync_at"]
    assert after["last_attempt_at"] is None


async def test_allowlist_still_prunes_outside_the_selection_on_a_partial_listing(fake) -> None:
    cid = await add_live_connection()
    for name in ("a", "b"):
        await put_repo(cid, name)
    async with get_sessionmaker()() as s:
        from hangar.persistence.models import ConnectionRow

        row = await s.get(ConnectionRow, cid)
        assert row is not None
        row.repo_allowlist = ["a"]
        await s.commit()
    fake.set_repos("a", "b")
    fake.complete = False

    await SyncService(get_sessionmaker()).sync_connection(cid)

    assert await repo_names(cid) == {"a"}  # operator configuration, not discovery
    assert fake.interrogated == ["a"]


@respx.mock(base_url=API, assert_all_called=False)
async def test_end_to_end_github_sync_prunes_a_deleted_repo(respx_mock) -> None:
    """The real GitHub adapter + SyncService: a complete paginated listing reconciles."""
    from tests.integration.test_request_measurement import register_fleet

    cid = await add_live_connection()
    await put_repo(cid, "deleted-upstream")
    register_fleet(respx_mock, 3)

    assert await SyncService(get_sessionmaker()).sync_connection(cid) == 3

    assert await repo_names(cid) == {"repo-0", "repo-1", "repo-2"}
    row = await repo_row(cid, "repo-1")
    assert row is not None and row.provider_repo_id == "5001"


async def test_rename_chain_keeps_every_snapshot(fake) -> None:
    """Regression (spec 006 review): a→b while b→c used to move a onto b's row and DELETE b's
    snapshot (and its remediation overlays) instead of moving it to c."""
    cid = await add_live_connection()
    await put_repo(cid, "a", provider_repo_id="id-X", open_prs=1)
    await put_repo(cid, "b", provider_repo_id="id-Y", open_prs=2)
    await put_remediation(cid, "b")
    fake.listing = [
        DiscoveredRepo(name="b", provider_id="id-X"),
        DiscoveredRepo(name="c", provider_id="id-Y"),
    ]
    fake.behavior["b"] = "error"  # keep the moved snapshots visible as they were moved
    fake.behavior["c"] = "error"

    await SyncService(get_sessionmaker()).sync_connection(cid)

    assert await repo_names(cid) == {"b", "c"}
    b, c = await repo_row(cid, "b"), await repo_row(cid, "c")
    assert b is not None and b.open_prs == 1 and b.provider_repo_id == "id-X"
    assert c is not None and c.open_prs == 2 and c.provider_repo_id == "id-Y"
    async with get_sessionmaker()() as s:
        rem = await s.get(
            RemediationRow, {"connection_id": cid, "repo_id": "c", "check_id": "license"}
        )
        assert rem is not None
    assert (await connection_row(cid)).last_attempt["renamed"] == 2


async def test_rename_swap_keeps_both_snapshots(fake) -> None:
    cid = await add_live_connection()
    await put_repo(cid, "a", provider_repo_id="id-X", open_prs=1)
    await put_repo(cid, "b", provider_repo_id="id-Y", open_prs=2)
    fake.listing = [
        DiscoveredRepo(name="b", provider_id="id-X"),
        DiscoveredRepo(name="a", provider_id="id-Y"),
    ]
    fake.behavior["a"] = fake.behavior["b"] = "error"

    await SyncService(get_sessionmaker()).sync_connection(cid)

    a, b = await repo_row(cid, "a"), await repo_row(cid, "b")
    assert a is not None and a.provider_repo_id == "id-Y" and a.open_prs == 2
    assert b is not None and b.provider_repo_id == "id-X" and b.open_prs == 1


async def test_rename_confirmed_later_keeps_the_fresher_snapshot(fake) -> None:
    """The new name was already observed (a partial listing could not confirm the rename);
    the complete listing must keep that fresher row, not overwrite it with the old one."""
    cid = await add_live_connection()
    await put_repo(cid, "old-name", provider_repo_id="id-new-name", open_prs=9)
    await put_repo(cid, "new-name", provider_repo_id="id-new-name", open_prs=3)
    fake.set_repos("new-name")
    fake.behavior["new-name"] = "error"

    await SyncService(get_sessionmaker()).sync_connection(cid)

    assert await repo_names(cid) == {"new-name"}
    row = await repo_row(cid, "new-name")
    assert row is not None and row.open_prs == 3
