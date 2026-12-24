"""Spec 006 US4 / FR-024 and issue #226 — measure actual provider requests per sync cycle.

The real GitHub adapter and ``SyncService`` run against a respx-mocked API. The meter the
service records in ``last_attempt.requests`` must equal the number of HTTP requests respx
actually saw (pagination and per-repo calls included), so the figure an operator reads is
the real cost, not an estimate; ``last_attempt.revalidated`` must equal the requests answered
``304``. The per-repo and pagination costs are printed (``pytest -s``) so the numbers quoted in
``docs/sync-cost.md`` are reproducible.

Two repository shapes are measured:

* ``typical`` — a repository with one commit on ``main``, a README, a licence, a lockfile, a
  Dependabot config and one workflow, protected, with a release. Every GitHub resource carries
  a content ETag and honours ``If-None-Match``, as the real API does.
* ``empty`` — the shape issue #226 measured: every per-repo read but a few answers 404, so no
  head commit and no tree can be read (the fallback path), and the branch is unprotected.

Before issue #226 (main at 58b3ce4, measured by running this fixture against that revision):
``typical`` cost 50 requests on every cycle, 49 of them quota-consuming even when nothing had
changed; ``empty`` cost 65. #229 brought ``typical`` to 16 / 13 (2 quota-consuming); this
change reads signed-commit enforcement from the branch-protection body and settles a
head-less repository's file questions with one root-directory read
(``test_each_endpoint_is_read_at_most_the_locked_number_of_times`` pins every endpoint).
"""

from __future__ import annotations

import base64
import collections
import hashlib
import json
import math
import re

import httpx
import pytest
import respx

from hangar.config import get_settings
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import RepoRow
from hangar.providers import registry
from hangar.providers.github.adapter import GitHubAdapter
from hangar.services.sync import SyncService
from tests.integration.sync_fakes import add_live_connection, connection_row

API = "https://api.github.com"
_PER_PAGE = 100

# The bounds this change establishes (asserted below; documented in docs/sync-cost.md).
# was 50 before #226; 15 after #226, +1 dependency-graph read (#110), +1 README blob (#263),
# +1 private-vulnerability-reporting read (catalog v3)
TYPICAL_FIRST_READ = 18
TYPICAL_UNCHANGED_HTTP = 14  # was 50; 13 of the 14 are revalidations (304), incl. #110's and v3's
TYPICAL_UNCHANGED_QUOTA = 1  # was 49 (2 after #229): the 204 vulnerability-alerts read
EMPTY_FALLBACK = 14  # was 65: one root-directory read settles the ~50 per-path probes


@pytest.fixture(autouse=True)
def _fresh_adapter(monkeypatch):
    """Every test here reuses the connection id ``gh-acme``; the registry's adapter is a
    process-wide singleton whose ETag and tree memory is keyed by connection. A fresh adapter
    per test keeps each measurement independent of the tests that ran before it."""
    monkeypatch.setitem(registry._ADAPTERS, "github", GitHubAdapter())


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


def _sha(*parts: object) -> str:
    return hashlib.sha1("/".join(map(str, parts)).encode()).hexdigest()


def _b64(text: str) -> dict:
    return {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}


# The typical repository's committed files (path -> text).
_FILES = {
    "README.md": "# repo\n",
    "LICENSE": "MIT\n",
    "CONTRIBUTING.md": "PRs welcome\n",
    "package-lock.json": "{}\n",
    ".github/dependabot.yml": "version: 2\nupdates: []\n",
    ".github/workflows/ci.yml": (
        "on:\n  pull_request:\njobs:\n  t:\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - uses: actions/checkout@" + "a" * 40 + "\n"
    ),
    "src/app.py": "print('hi')\n",
}


def _etagged(request: httpx.Request, status: int, body: object) -> httpx.Response:
    """A response with a content ETag that honours ``If-None-Match`` (as GitHub does)."""
    etag = '"' + hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest() + '"'
    if request.headers.get("If-None-Match") == etag:
        return httpx.Response(304, headers={"ETag": etag})
    return httpx.Response(status, headers={"ETag": etag}, json=body)


def register_fleet(mock: respx.MockRouter, n: int, shape: str = "typical") -> None:
    """Mock an org of ``n`` repos: a paginated listing (with ETags) plus every per-repo call.

    The listing honours ``If-None-Match`` so a second cycle sees 304s. ``shape`` selects the
    per-repo answers (see the module docstring); anything unmocked is a 404 (absent).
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
        return _etagged(request, 200, _repo_json(int(match.group(1))))

    mock.get(f"{API}/orgs/acme/repos").mock(side_effect=listing)
    mock.get(url__regex=r".*/repos/acme/repo-\d+$").mock(side_effect=repo)
    if shape == "typical":
        _register_typical(mock)
    else:
        assert shape == "empty"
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
        side_effect=lambda r: _etagged(r, 200, {"two_factor_requirement_enabled": True})
    )
    mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))


def _repo_of(request: httpx.Request) -> str:
    match = re.search(r"/repos/acme/(repo-\d+)/", request.url.path)
    assert match is not None
    return match.group(1)


def _register_typical(mock: respx.MockRouter) -> None:
    def head(request: httpx.Request) -> httpx.Response:
        repo = _repo_of(request)
        return _etagged(
            request,
            200,
            {
                "sha": _sha(repo, "head"),
                "commit": {"committer": {"date": "2026-12-01T00:00:00Z"}},
            },
        )

    def tree(request: httpx.Request) -> httpx.Response:
        repo = _repo_of(request)
        # GitHub resolves a tree by commit SHA or by branch name; here both name the head.
        assert request.url.path.endswith((_sha(repo, "head"), "/main"))
        items = [
            {"path": p, "mode": "100644", "type": "blob", "sha": _sha(repo, p)} for p in _FILES
        ] + [
            {"path": d, "mode": "040000", "type": "tree", "sha": _sha(repo, d)}
            for d in (".github", ".github/workflows", "src")
        ]
        body = {"sha": _sha(repo, "tree"), "tree": items, "truncated": False}
        return _etagged(request, 200, body)

    def blob(request: httpx.Request) -> httpx.Response:
        repo = _repo_of(request)
        wanted = request.url.path.rsplit("/", 1)[1]
        for path, text in _FILES.items():
            if _sha(repo, path) == wanted:
                return _etagged(request, 200, _b64(text))
        return httpx.Response(404)

    def contents(request: httpx.Request) -> httpx.Response:
        # The pre-#226 read path (and the fallback): one contents request per path.
        path = request.url.path.split("/contents/", 1)[1]
        if path in _FILES:
            return _etagged(request, 200, {"type": "file", "path": path, **_b64(_FILES[path])})
        if path == ".github/workflows":
            listing = [{"type": "file", "name": "ci.yml", "path": ".github/workflows/ci.yml"}]
            return _etagged(request, 200, listing)
        return httpx.Response(404, json={"message": "Not Found"})

    def fixed(status: int, body: object):
        return lambda request: _etagged(request, status, body)

    base = r".*/repos/acme/repo-\d+"
    mock.get(url__regex=base + r"/commits/main$").mock(side_effect=head)
    mock.get(url__regex=base + r"/git/trees/.*").mock(side_effect=tree)
    mock.get(url__regex=base + r"/git/blobs/.*").mock(side_effect=blob)
    mock.get(url__regex=base + r"/contents/.*").mock(side_effect=contents)
    # GitHub's branch-protection body states whether signed commits are required.
    mock.get(url__regex=base + r"/branches/main/protection$").mock(
        side_effect=fixed(200, {"url": "x", "required_signatures": {"url": "x", "enabled": False}})
    )
    mock.get(url__regex=base + r"/actions/permissions/workflow$").mock(
        side_effect=fixed(200, {"default_workflow_permissions": "read"})
    )
    mock.get(url__regex=base + r"/code-scanning/analyses.*").mock(
        side_effect=fixed(200, [{"id": 1}])
    )
    mock.get(url__regex=base + r"/releases/latest$").mock(
        side_effect=fixed(200, {"published_at": "2026-11-30T00:00:00Z", "assets": []})
    )
    mock.get(url__regex=base + r"/pulls.*").mock(side_effect=fixed(200, []))
    mock.get(url__regex=base + r"/actions/runs.*").mock(
        side_effect=fixed(200, {"workflow_runs": [{"conclusion": "success"}]})
    )
    mock.get(url__regex=base + r"/dependabot/alerts.*").mock(side_effect=fixed(200, []))
    mock.get(url__regex=base + r"/vulnerability-alerts$").mock(return_value=httpx.Response(204))
    mock.get(url__regex=base + r"/automated-security-fixes$").mock(
        side_effect=fixed(200, {"enabled": True, "paused": False})
    )
    # The dependency graph is on: the head-vs-head comparison answers an empty diff (#110).
    mock.get(url__regex=base + r"/dependency-graph/compare/.*").mock(side_effect=fixed(200, []))
    mock.get(url__regex=base + r"/private-vulnerability-reporting$").mock(
        side_effect=fixed(200, {"enabled": True})
    )


def _listing_calls(mock: respx.MockRouter) -> int:
    return sum(1 for c in mock.calls if c.request.url.path == "/orgs/acme/repos")


# Interrogation through respx+githubkit takes ~15 ms per request, so the fleets below cap the
# per-cycle budget: pagination is measured over the whole listing while only ``budget`` repos
# are interrogated. Cost of a full cycle = listing pages + N x per_repo.
@pytest.mark.parametrize(
    ("n", "budget", "shape", "per_repo_cost"),
    [
        (1, 1, "empty", EMPTY_FALLBACK),
        (100, 2, "empty", EMPTY_FALLBACK),
        (1, 1, "typical", TYPICAL_FIRST_READ),
        (250, 3, "typical", TYPICAL_FIRST_READ),
    ],
)
@respx.mock(base_url=API, assert_all_called=False)
async def test_recorded_requests_equal_real_http_requests(
    respx_mock, monkeypatch, n, budget, shape, per_repo_cost
):
    monkeypatch.setattr(get_settings(), "sync_repos_per_cycle", budget)
    cid = await add_live_connection()
    register_fleet(respx_mock, n, shape)

    observed = await SyncService(get_sessionmaker()).sync_connection(cid)

    attempt = (await connection_row(cid)).last_attempt
    listing = _listing_calls(respx_mock)
    per_repo = (len(respx_mock.calls) - listing) / budget
    print(
        f"\n[requests] shape={shape} repos={n} listing_pages={listing} "
        f"per_repo={per_repo:g} measured={attempt['requests']} "
        f"full_cycle={listing + n * per_repo:g}"
    )
    assert observed == budget and attempt["deferred"] == n - budget
    assert attempt["listed"] == n and attempt["listing_complete"] is True
    assert attempt["requests"] == len(respx_mock.calls), "meter must equal real HTTP requests"
    # Pagination: one request per page of 100, plus one empty terminating page when the last
    # page is full (the listing has no other end marker).
    assert listing == math.ceil(n / _PER_PAGE) + (1 if n % _PER_PAGE == 0 else 0)
    # Every repo costs the same bounded number of calls: no hidden fan-out with fleet size.
    assert per_repo == per_repo_cost


@respx.mock(base_url=API, assert_all_called=False)
async def test_second_cycle_revalidates_the_listing(respx_mock, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "sync_repos_per_cycle", 2)
    cid = await add_live_connection()
    register_fleet(respx_mock, 150, "empty")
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
    assert attempt["revalidated"] == sum(1 for c in second if c.response.status_code == 304)
    # Fair progress: the second cycle interrogates two repos the first one did not.
    print(f"\n[requests] second cycle repos=150 measured={attempt['requests']}")


@respx.mock(base_url=API, assert_all_called=False)
async def test_an_unchanged_repo_costs_almost_no_quota(respx_mock, monkeypatch) -> None:
    """Issue #226: the second read of an unchanged repository is answered by conditional
    requests (304, which GitHub documents as not charged) and the remembered tree and blobs,
    and it reaches exactly the determinations of the first, full read."""
    monkeypatch.setattr(get_settings(), "sync_repos_per_cycle", 3)
    cid = await add_live_connection()
    register_fleet(respx_mock, 3, "typical")
    svc = SyncService(get_sessionmaker())
    await svc.sync_connection(cid)
    first = len(respx_mock.calls)
    first_read = await _snapshots(cid)

    await svc.sync_connection(cid)

    second = list(respx_mock.calls)[first:]
    attempt = (await connection_row(cid)).last_attempt
    assert attempt["observed"] == 3 and attempt["requests"] == len(second)
    assert attempt["revalidated"] == sum(1 for c in second if c.response.status_code == 304)
    per_repo = [c for c in second if c.request.url.path != "/orgs/acme/repos"]
    http_per_repo = len(per_repo) / 3
    quota_per_repo = sum(1 for c in per_repo if c.response.status_code != 304) / 3
    print(
        f"\n[requests] unchanged typical repo: http={http_per_repo:g} "
        f"quota={quota_per_repo:g} (before #226: http=50 quota=49)"
    )
    assert http_per_repo == TYPICAL_UNCHANGED_HTTP
    assert quota_per_repo == TYPICAL_UNCHANGED_QUOTA
    # No tree and no file content is re-read: both are keyed by an unchanged SHA.
    assert not [c for c in second if "/git/trees/" in c.request.url.path]
    assert not [c for c in second if "/git/blobs/" in c.request.url.path]
    assert await _snapshots(cid) == first_read
    for name, snap in first_read.items():
        assert snap["observed_revision"] == _sha(name, "head")
        # Read from the tree and blobs: README/licence/lockfile/Dependabot/workflow present.
        assert "readme" not in snap["fails"] and "lockfile" not in snap["fails"]
        assert "dependabot_updates" not in snap["fails"]
        assert {"security_md", "codeowners", "cooldown", "dep_review"} <= set(snap["fails"])
        assert "ci_tests_on_pr" not in snap["fails"]


async def _snapshots(cid: str) -> dict[str, dict]:
    async with get_sessionmaker()() as session:
        out = {}
        for i in range(3):
            row = await session.get(RepoRow, (f"repo-{i}", cid))
            assert row is not None
            out[row.id] = {
                "fails": list(row.fails),
                "unknowns": list(row.unknowns),
                "unknown_reasons": dict(row.unknown_reasons or {}),
                "evaluated": list(row.evaluated or []),
                "observed_revision": row.observed_revision,
                "release_pending_days": row.release_pending_days,
            }
        return out


# --------------------------------------------------------------------- per-endpoint budget
def _endpoint(request: httpx.Request) -> str:
    """The endpoint a request hit, with the repository and object ids folded out."""
    path = re.sub(r"/repos/acme/repo-\d+", "/repos/{r}", request.url.path)
    path = re.sub(r"/[0-9a-f]{40}\.\.\.[0-9a-f]{40}$", "/{head}...{head}", path)
    path = re.sub(r"/[0-9a-f]{40}$", "/{sha}", path)
    return re.sub(r"/contents/.+$", "/contents/{path}", path)


def _by_endpoint(calls: list) -> dict[tuple[str, int], int]:
    return dict(collections.Counter((_endpoint(c.request), c.response.status_code) for c in calls))


_FIRST_TYPICAL = {
    ("/orgs/acme/repos", 200): 1,
    ("/repos/{r}", 200): 1,
    ("/repos/{r}/commits/main", 200): 1,
    ("/repos/{r}/git/trees/{sha}", 200): 1,
    # the workflow, the Dependabot config and the README (readme_badges, #263)
    ("/repos/{r}/git/blobs/{sha}", 200): 3,
    ("/repos/{r}/branches/main/protection", 200): 1,  # also answers signed_commits
    ("/repos/{r}/actions/permissions/workflow", 200): 1,
    ("/repos/{r}/code-scanning/analyses", 200): 1,
    ("/repos/{r}/releases/latest", 200): 1,
    ("/repos/{r}/pulls", 200): 1,
    ("/repos/{r}/actions/runs", 200): 1,
    ("/repos/{r}/dependabot/alerts", 200): 1,
    ("/repos/{r}/vulnerability-alerts", 204): 1,
    ("/repos/{r}/automated-security-fixes", 200): 1,
    ("/repos/{r}/dependency-graph/compare/{head}...{head}", 200): 1,  # #110, revalidated
    ("/repos/{r}/private-vulnerability-reporting", 200): 1,  # catalog v3, revalidated
    ("/orgs/acme", 200): 1,
}
# The same repository, unchanged, next cycle: no tree, no blob; every read that can be
# revalidated is a 304; the vulnerability-alerts probe (204, no body to tag) is the only
# quota-consuming request.
_UNCHANGED_TYPICAL = {
    (endpoint, 304): n
    for (endpoint, _status), n in _FIRST_TYPICAL.items()
    if "/git/" not in endpoint and "vulnerability-alerts" not in endpoint
} | {("/repos/{r}/vulnerability-alerts", 204): 1}
# No head commit, an unprotected branch: one root-directory read instead of a contents
# probe per candidate path, and no required_signatures read (an unprotected branch cannot
# require signatures).
_FIRST_EMPTY = {
    ("/orgs/acme/repos", 200): 1,
    ("/repos/{r}", 200): 1,
    ("/repos/{r}/commits/main", 404): 1,
    ("/repos/{r}/contents", 404): 1,
    ("/repos/{r}/branches/main/protection", 404): 1,
    ("/repos/{r}/actions/permissions/workflow", 404): 1,
    ("/repos/{r}/code-scanning/analyses", 404): 1,
    ("/repos/{r}/releases/latest", 404): 1,
    ("/repos/{r}/pulls", 200): 1,
    ("/repos/{r}/actions/runs", 200): 1,
    ("/repos/{r}/dependabot/alerts", 200): 1,
    ("/repos/{r}/vulnerability-alerts", 404): 1,
    ("/repos/{r}/automated-security-fixes", 404): 1,
    ("/repos/{r}/private-vulnerability-reporting", 404): 1,
    ("/orgs/acme", 200): 1,
}


@pytest.mark.parametrize(
    ("shape", "first", "unchanged"),
    [
        ("typical", _FIRST_TYPICAL, _UNCHANGED_TYPICAL),
        (
            "empty",
            _FIRST_EMPTY,
            # Nothing 404s into a 304: only the bodies that were read are revalidated.
            {
                (e, 304 if e in ("/orgs/acme/repos", "/repos/{r}", "/orgs/acme") else s): n
                for (e, s), n in _FIRST_EMPTY.items()
            },
        ),
    ],
)
@respx.mock(base_url=API, assert_all_called=False)
async def test_each_endpoint_is_read_at_most_the_locked_number_of_times(
    respx_mock, monkeypatch, shape, first, unchanged
) -> None:
    """Issue #226: the request budget is pinned per endpoint, not only in total, so a change
    that adds a read — or trades one endpoint for another — fails here by name."""
    monkeypatch.setattr(get_settings(), "sync_repos_per_cycle", 1)
    cid = await add_live_connection()
    register_fleet(respx_mock, 1, shape)
    svc = SyncService(get_sessionmaker())

    await svc.sync_connection(cid)
    first_calls = list(respx_mock.calls)
    await svc.sync_connection(cid)
    second_calls = list(respx_mock.calls)[len(first_calls) :]

    assert _by_endpoint(first_calls) == first
    assert _by_endpoint(second_calls) == unchanged
    assert (await connection_row(cid)).last_attempt["requests"] == len(second_calls)
