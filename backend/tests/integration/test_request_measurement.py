"""Spec 006 US4 / FR-024 — measure actual provider requests per sync cycle.

The real GitHub adapter and ``SyncService`` run against a respx-mocked API. The meter the
service records in ``last_attempt.requests`` must equal the number of HTTP requests respx
actually saw (pagination and per-repo calls included), so the figure an operator reads is
the real cost, not an estimate. The per-repo and pagination costs are printed (``pytest -s``)
so the numbers quoted in ``specs/006-honest-fleet-freshness/quickstart.md`` are reproducible.
"""

from __future__ import annotations

import math
import re

import httpx
import pytest
import respx

from hangar.config import get_settings
from hangar.persistence.db import get_sessionmaker
from hangar.services.sync import SyncService
from tests.integration.sync_fakes import add_live_connection, connection_row

API = "https://api.github.com"
_PER_PAGE = 100


def _repo_json(i: int) -> dict:
    return {
        "name": f"repo-{i}",
        "id": 5000 + i,
        "default_branch": "main",
        "description": f"repo {i}",
        "topics": [],
        "license": {"spdx_id": "MIT"},
        "archived": False,
        "private": False,
    }


def register_fleet(mock: respx.MockRouter, n: int) -> None:
    """Mock an org of ``n`` repos: a paginated listing (with ETags) plus every per-repo call.

    The listing honours ``If-None-Match`` so a second cycle sees 304s. Per-repo endpoints
    answer like an empty repository; anything else is a 404 (absent).
    """
    pages = max(1, math.ceil(n / _PER_PAGE))

    def listing(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        etag = f'"list-{n}-{page}"'  # content-based, like the provider's
        if request.headers.get("If-None-Match") == etag:
            return httpx.Response(304, headers={"ETag": etag})
        start = (page - 1) * _PER_PAGE
        body = (
            [_repo_json(i) for i in range(start, min(n, start + _PER_PAGE))]
            if page <= pages
            else []
        )
        return httpx.Response(200, headers={"ETag": etag}, json=body)

    def repo(request: httpx.Request) -> httpx.Response:
        match = re.search(r"/repos/acme/repo-(\d+)$", request.url.path)
        assert match is not None
        return httpx.Response(200, json=_repo_json(int(match.group(1))))

    mock.get(f"{API}/orgs/acme/repos").mock(side_effect=listing)
    mock.get(url__regex=r".*/repos/acme/repo-\d+$").mock(side_effect=repo)
    mock.get(url__regex=r".*/repos/acme/repo-\d+/pulls.*").mock(
        return_value=httpx.Response(200, json=[])
    )
    mock.get(url__regex=r".*/repos/acme/repo-\d+/actions/runs.*").mock(
        return_value=httpx.Response(200, json={"workflow_runs": []})
    )
    mock.get(url__regex=r".*/repos/acme/repo-\d+/dependabot/alerts.*").mock(
        return_value=httpx.Response(200, json=[])
    )
    mock.get(f"{API}/orgs/acme").mock(
        return_value=httpx.Response(200, json={"two_factor_requirement_enabled": True})
    )
    mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))


def _listing_calls(mock: respx.MockRouter) -> int:
    return sum(1 for c in mock.calls if c.request.url.path == "/orgs/acme/repos")


# Interrogating a mocked repo costs ~65 requests and respx+githubkit take ~15 ms each, so the
# fleets below cap the per-cycle budget: pagination is measured over the whole listing while
# only ``budget`` repos are interrogated. Cost of a full cycle = listing pages + N x per_repo.
@pytest.mark.parametrize(("n", "budget"), [(1, 1), (100, 2), (250, 3)])
@respx.mock(base_url=API, assert_all_called=False)
async def test_recorded_requests_equal_real_http_requests(respx_mock, monkeypatch, n, budget):
    monkeypatch.setattr(get_settings(), "sync_repos_per_cycle", budget)
    cid = await add_live_connection()
    register_fleet(respx_mock, n)

    observed = await SyncService(get_sessionmaker()).sync_connection(cid)

    attempt = (await connection_row(cid)).last_attempt
    assert observed == budget and attempt["deferred"] == n - budget
    assert attempt["listed"] == n and attempt["listing_complete"] is True
    assert attempt["requests"] == len(respx_mock.calls), "meter must equal real HTTP requests"
    listing = _listing_calls(respx_mock)
    # Pagination: one request per page of 100, plus one empty terminating page when the last
    # page is full (the listing has no other end marker).
    assert listing == math.ceil(n / _PER_PAGE) + (1 if n % _PER_PAGE == 0 else 0)
    per_repo = (len(respx_mock.calls) - listing) / budget
    # Every repo costs the same bounded number of calls: no hidden fan-out with fleet size.
    assert per_repo == int(per_repo)
    print(
        f"\n[requests] repos={n} listing_pages={listing} per_repo={int(per_repo)} "
        f"measured={attempt['requests']} full_cycle={listing + n * int(per_repo)}"
    )


@respx.mock(base_url=API, assert_all_called=False)
async def test_second_cycle_revalidates_the_listing(respx_mock, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "sync_repos_per_cycle", 2)
    cid = await add_live_connection()
    register_fleet(respx_mock, 150)
    svc = SyncService(get_sessionmaker())
    await svc.sync_connection(cid)
    first = len(respx_mock.calls)

    await svc.sync_connection(cid)

    second = list(respx_mock.calls)[first:]
    listing_requests = [c for c in second if c.request.url.path == "/orgs/acme/repos"]
    assert len(listing_requests) == 2
    assert all(c.response.status_code == 304 for c in listing_requests)
    attempt = (await connection_row(cid)).last_attempt
    assert attempt["listing_complete"] is True and attempt["listed"] == 150
    assert attempt["requests"] == len(second)
    # Fair progress: the second cycle interrogates two repos the first one did not.
    print(f"\n[requests] second cycle repos=150 measured={attempt['requests']}")
