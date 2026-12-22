"""Issue #226 / #222 — file questions answered from one head-commit tree, honestly.

The GitHub and Gitea adapters read the default-branch head commit, answer file presence from
its recursive tree, pin every other file read to that commit, and record it as the snapshot's
``observed_revision``. These tests pin the honest-state edges: a truncated tree never
fabricates an absence, an unreadable head claims no revision, an empty repository is not an
error, a symlink is read through the API that follows it, and the conditional reads answer a
304 with exactly what the full read returned.
"""

from __future__ import annotations

import base64

import httpx
import pytest
import respx

from hangar.domain.models import Capability, ProviderConnection, UnknownReason
from hangar.providers.base import metered
from hangar.providers.gitea.adapter import GiteaAdapter
from hangar.providers.github.adapter import GitHubAdapter

API = "https://api.github.com"
HEAD = "c0ffee" + "0" * 34
_REPO = {
    "name": "hangar",
    "id": 1,
    "default_branch": "main",
    "description": "d",
    "topics": ["t"],
    "license": {"spdx_id": "MIT"},
}


def _conn(**over) -> ProviderConnection:
    data = dict(
        id="gh-tree",
        label="gh:acme",
        provider_type="github",
        scope="org",
        auth_mode="PAT",
        owner="acme",
        granted_capabilities={
            Capability.read_files,
            Capability.read_settings,
            Capability.read_alerts,
            Capability.read_org_policy,
        },
        has_credential=True,
        token="ghp_x",
    )
    data.update(over)
    return ProviderConnection(**data)


def _b64(text: str) -> dict:
    return {
        "type": "file",
        "encoding": "base64",
        "content": base64.b64encode(text.encode()).decode(),
    }


def _base(mock: respx.MockRouter, *, head: httpx.Response | None = None) -> None:
    mock.get(f"{API}/repos/acme/hangar").mock(return_value=httpx.Response(200, json=_REPO))
    mock.get(f"{API}/repos/acme/hangar/commits/main").mock(
        return_value=head
        or httpx.Response(
            200, json={"sha": HEAD, "commit": {"committer": {"date": "2026-12-01T00:00:00Z"}}}
        )
    )
    mock.get(url__regex=r".*/repos/acme/hangar/pulls.*").mock(
        return_value=httpx.Response(200, json=[])
    )
    mock.get(url__regex=r".*/repos/acme/hangar/actions/runs.*").mock(
        return_value=httpx.Response(200, json={"workflow_runs": []})
    )
    mock.get(url__regex=r".*/repos/acme/hangar/dependabot/alerts.*").mock(
        return_value=httpx.Response(200, json=[])
    )


def _contents_calls(mock: respx.MockRouter) -> list[httpx.Request]:
    return [c.request for c in mock.calls if "/contents/" in c.request.url.path]


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_truncated_tree_never_fabricates_an_absence(respx_mock) -> None:
    """Present in the partial tree → present, unread. Not in it → read directly at the head
    commit; a 403 there is unknown, not a fail. binary_artifacts stays unknown."""
    _base(respx_mock)
    respx_mock.get(url__regex=rf".*/git/trees/{HEAD}.*").mock(
        return_value=httpx.Response(
            200,
            json={
                "truncated": True,
                "tree": [
                    {"path": "README.md", "mode": "100644", "type": "blob", "sha": "1" * 40},
                ],
            },
        )
    )
    respx_mock.get(f"{API}/repos/acme/hangar/contents/SECURITY.md").mock(
        return_value=httpx.Response(403, json={"message": "Forbidden"})
    )
    respx_mock.get(f"{API}/repos/acme/hangar/contents/CONTRIBUTING.md").mock(
        return_value=httpx.Response(200, json=_b64("hi"))
    )
    respx_mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.observed_revision == HEAD
    probed = {r.url.path.split("/contents/", 1)[1] for r in _contents_calls(respx_mock)}
    assert "README.md" not in probed  # answered by the (partial) tree
    assert {"SECURITY.md", "CONTRIBUTING.md"} <= probed  # not in it → read directly
    # Every direct read is pinned to the commit the snapshot names.
    assert all(r.url.params.get("ref") == HEAD for r in _contents_calls(respx_mock))
    assert "readme" not in repo.fails and "contributing" not in repo.fails
    assert repo.unknown_reasons["security_md"] is UnknownReason.missing_permission
    assert "security_md" not in repo.fails
    assert repo.unknown_reasons["binary_artifacts"] is UnknownReason.undeterminable
    # The workflow list is read from the directory, since the tree may have cut it short.
    assert ".github/workflows" in probed


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_complete_tree_answers_every_presence_question(respx_mock) -> None:
    _base(respx_mock)
    respx_mock.get(url__regex=rf".*/git/trees/{HEAD}.*").mock(
        return_value=httpx.Response(
            200,
            json={
                "truncated": False,
                "tree": [
                    {"path": "README.md", "mode": "100644", "type": "blob", "sha": "1" * 40},
                    {
                        "path": ".github/ISSUE_TEMPLATE",
                        "mode": "040000",
                        "type": "tree",
                        "sha": "2" * 40,
                    },
                ],
            },
        )
    )
    respx_mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None
    assert _contents_calls(respx_mock) == []  # no per-path probe at all
    assert "readme" not in repo.fails and "templates" not in repo.fails  # a directory counts
    assert {"security_md", "contributing", "lockfile", "sbom"} <= set(repo.fails)
    assert "binary_artifacts" not in repo.fails + repo.unknowns


def test_the_manifest_paths_are_tracked_tree_paths() -> None:
    """Spec 018 SC-004: the package_manifest fact is answered from the tree index, so the paths
    it rests on are tracked like every other presence question (no new request)."""
    from hangar.providers.gitea.detection import _TREE_PATHS as GITEA_TREE_PATHS
    from hangar.providers.github.detection import _TREE_PATHS
    from hangar.providers.traits import MANIFEST_PATHS

    # Deliberately widened by #274 (Go, Ruby, PHP, Pipenv): the manifests and their lockfiles
    # are presence lookups in the one tree already read.
    assert set(MANIFEST_PATHS) == {
        "package.json",
        "pyproject.toml",
        "Cargo.toml",
        "go.mod",
        "Gemfile",
        "composer.json",
        "Pipfile",
    }
    lockfiles = {"go.sum", "Gemfile.lock", "composer.lock", "Pipfile.lock"}
    for tracked in (_TREE_PATHS, GITEA_TREE_PATHS):
        assert set(MANIFEST_PATHS) | lockfiles <= set(tracked)


@pytest.mark.parametrize(
    ("paths", "manifest"),
    [(["package.json"], True), (["pyproject.toml"], True), ([], False)],
)
@respx.mock(base_url=API, assert_all_called=False)
async def test_a_complete_tree_answers_the_repository_facts_without_a_probe(
    respx_mock, paths: list[str], manifest: bool
) -> None:
    from hangar.domain.models import RepoTrait

    _base(respx_mock)
    tree = [{"path": "README.md", "mode": "100644", "type": "blob", "sha": "1" * 40}]
    tree += [{"path": p, "mode": "100644", "type": "blob", "sha": "3" * 40} for p in paths]
    respx_mock.get(url__regex=rf".*/git/trees/{HEAD}.*").mock(
        return_value=httpx.Response(200, json={"truncated": False, "tree": tree})
    )
    respx_mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    assert _contents_calls(respx_mock) == []  # no per-path probe for any fact
    assert repo.traits[RepoTrait.package_manifest].value is manifest
    assert repo.traits[RepoTrait.has_dockerfile].value is False
    assert HEAD[:7] in repo.traits[RepoTrait.has_dockerfile].evidence


@respx.mock(base_url=API, assert_all_called=False)
async def test_an_empty_repository_is_a_snapshot_without_a_revision(respx_mock) -> None:
    """GitHub answers 409 "Git Repository is empty" for its commits and trees: no files,
    no revision — not an interrogation error that keeps a stale snapshot forever."""
    _base(respx_mock, head=httpx.Response(409, json={"message": "Git Repository is empty."}))
    respx_mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.observed_revision is None
    assert _contents_calls(respx_mock) == []
    assert not [c for c in respx_mock.calls if "/git/trees/" in c.request.url.path]
    assert {"readme", "security_md", "lockfile"} <= set(repo.fails)
    assert "binary_artifacts" not in repo.fails + repo.unknowns  # nothing committed


@respx.mock(base_url=API, assert_all_called=False)
async def test_an_unreadable_head_claims_no_revision(respx_mock) -> None:
    """A 403 on the head commit: no revision, binary_artifacts is a permission unknown, and
    the files are probed as before (unpinned — there is no commit to pin them to). The
    root directory lists files, so the root read settles nothing (see the tests below)."""
    _base(respx_mock, head=httpx.Response(403, json={"message": "Forbidden"}))
    respx_mock.get(f"{API}/repos/acme/hangar/contents").mock(
        return_value=httpx.Response(200, json=[{"type": "file", "name": "a.py", "path": "a.py"}])
    )
    respx_mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.observed_revision is None
    assert repo.unknown_reasons["binary_artifacts"] is UnknownReason.missing_permission
    assert _contents_calls(respx_mock)
    assert all("ref" not in r.url.params for r in _contents_calls(respx_mock))


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_symlinked_file_is_read_through_the_contents_api(respx_mock) -> None:
    """A symlink's blob is the link target's path, not the file: read it the way the old
    path did (the contents API follows it), pinned to the head commit."""
    _base(respx_mock)
    respx_mock.get(url__regex=rf".*/git/trees/{HEAD}.*").mock(
        return_value=httpx.Response(
            200,
            json={
                "truncated": False,
                "tree": [
                    {"path": "Dockerfile", "mode": "120000", "type": "blob", "sha": "3" * 40},
                ],
            },
        )
    )
    docker = respx_mock.get(f"{API}/repos/acme/hangar/contents/Dockerfile").mock(
        return_value=httpx.Response(200, json=_b64("FROM python:3.12\n"))
    )
    respx_mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and "pinned_deps" in repo.fails
    assert docker.called and docker.calls.last.request.url.params["ref"] == HEAD
    assert not [c for c in respx_mock.calls if "/git/blobs/" in c.request.url.path]


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_304_answers_with_the_remembered_value_and_is_counted(respx_mock) -> None:
    adapter = GitHubAdapter()
    conn = _conn()
    gh = adapter._client(conn)
    path = "/repos/acme/hangar/actions/permissions/workflow"
    route = respx_mock.get(f"{API}{path}")
    route.mock(
        side_effect=[
            httpx.Response(
                200,
                headers={"ETag": '"w1"'},
                json={"default_workflow_permissions": "write", "noise": "x"},
            ),
            httpx.Response(304, headers={"ETag": '"w1"'}),
        ]
    )
    project = lambda b: {"default_workflow_permissions": b["default_workflow_permissions"]}  # noqa: E731
    with metered() as meter:
        first = await adapter._cached_get(gh, conn.id, path, project=project)
        second = await adapter._cached_get(gh, conn.id, path, project=project)
    assert first == second == {"default_workflow_permissions": "write"}
    assert route.calls.last.request.headers["If-None-Match"] == '"w1"'
    assert (meter.count, meter.not_modified, meter.quota_cost) == (2, 1, 1)


@respx.mock(base_url=API, assert_all_called=False)
async def test_conditional_memory_is_connection_scoped(respx_mock) -> None:
    """Two connections reading a same-named repo never answer each other's 304."""
    adapter = GitHubAdapter()
    a, b = _conn(id="gh-a"), _conn(id="gh-b")
    path = "/repos/acme/hangar/automated-security-fixes"
    route = respx_mock.get(f"{API}{path}").mock(
        return_value=httpx.Response(200, headers={"ETag": '"e"'}, json={"enabled": True})
    )
    await adapter._cached_get(adapter._client(a), a.id, path)
    await adapter._cached_get(adapter._client(b), b.id, path)
    assert "If-None-Match" not in route.calls[1].request.headers


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_304_to_an_unconditional_read_is_an_error_not_a_value(respx_mock) -> None:
    """A provider that answers 304 without a validator gives nothing to decide on: the
    repo's read fails (its snapshot is kept) rather than inventing a body."""
    adapter = GitHubAdapter()
    conn = _conn()
    respx_mock.get(f"{API}/repos/acme/hangar/automated-security-fixes").mock(
        return_value=httpx.Response(304)
    )
    with pytest.raises(RuntimeError, match="304"):
        await adapter._cached_get(
            adapter._client(conn), conn.id, "/repos/acme/hangar/automated-security-fixes"
        )


@respx.mock(base_url=API, assert_all_called=False)
async def test_the_reported_quota_is_recorded_per_connection(respx_mock) -> None:
    adapter = GitHubAdapter()
    conn = _conn()
    respx_mock.get(f"{API}/orgs/acme").mock(
        return_value=httpx.Response(
            200,
            json={},
            headers={
                "X-RateLimit-Limit": "5000",
                "X-RateLimit-Remaining": "4321",
                "X-RateLimit-Reset": "1900000000",
            },
        )
    )
    await adapter._cached_get(adapter._client(conn), conn.id, "/orgs/acme")
    quota = adapter.quota(conn)
    assert quota is not None and (quota.limit, quota.remaining) == (5000, 4321)
    assert quota.reset_at is not None and int(quota.reset_at.timestamp()) == 1900000000
    assert adapter.quota(_conn(id="other")) is None


# ------------------------------------------------------------------------------- Gitea
GITEA_WEB = "https://gitea.example.com"
GITEA_API = f"{GITEA_WEB}/api/v1"


def _gitea_conn() -> ProviderConnection:
    return ProviderConnection(
        id="gitea-tree",
        label="gitea:acme",
        provider_type="gitea",
        scope="org",
        auth_mode="Scoped token",
        base_url=GITEA_WEB,
        owner="acme",
        granted_capabilities={Capability.read_settings, Capability.read_files},
        has_credential=True,
        token="pat",
    )


def _gitea_base(mock: respx.MockRouter) -> None:
    mock.get(f"{GITEA_API}/repos/acme/hangar").mock(
        return_value=httpx.Response(
            200, json={"name": "hangar", "default_branch": "main", "description": "d", "id": 9}
        )
    )
    mock.get(f"{GITEA_API}/repos/acme/hangar/branches/main").mock(
        return_value=httpx.Response(
            200, json={"name": "main", "commit": {"id": HEAD, "timestamp": "2026-12-01T00:00:00Z"}}
        )
    )


@pytest.mark.parametrize("partial", [False, True])
@respx.mock(assert_all_called=False)
async def test_gitea_reads_the_head_tree_and_records_the_revision(respx_mock, partial) -> None:
    _gitea_base(respx_mock)
    items = [
        {"path": "README.md", "mode": "100644", "type": "blob", "sha": "1" * 40},
        {"path": ".gitea/workflows/ci.yml", "mode": "100644", "type": "blob", "sha": "2" * 40},
    ]
    respx_mock.get(url__regex=rf".*/git/trees/{HEAD}.*").mock(
        return_value=httpx.Response(
            200,
            json={
                "tree": items,
                "truncated": False,
                "total_count": len(items) + (5 if partial else 0),
            },
        )
    )
    respx_mock.get(f"{GITEA_API}/repos/acme/hangar/contents/.gitea/workflows/ci.yml").mock(
        return_value=httpx.Response(200, json=_b64("on:\n  pull_request:\n"))
    )
    respx_mock.get(f"{GITEA_API}/repos/acme/hangar/contents/.gitea/workflows").mock(
        return_value=httpx.Response(
            200, json=[{"type": "file", "name": "ci.yml", "path": ".gitea/workflows/ci.yml"}]
        )
    )
    respx_mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))

    with metered() as meter:
        repo = await GiteaAdapter().interrogate(_gitea_conn(), "hangar")

    assert repo is not None and repo.observed_revision == HEAD
    contents = _contents_calls(respx_mock)
    assert all(r.url.params.get("ref") == HEAD for r in contents)
    probed = {r.url.path.split("/contents/", 1)[1] for r in contents}
    # README.md's presence is answered by the tree; its one contents read is for its TEXT
    # (readme_badges, #263), pinned to the head commit like every other read.
    assert sum(1 for r in contents if r.url.path.endswith("/contents/README.md")) == 1
    assert "readme" not in repo.fails and "ci_tests_on_pr" not in repo.fails
    assert {"security_md", "lockfile"} <= set(repo.fails)
    if partial:
        # A tree shorter than its total count is partial: absences are read directly.
        assert "SECURITY.md" in probed
    else:
        assert probed == {".gitea/workflows/ci.yml", "README.md"}
        # repo, branch, tree, topics, protection, releases, pulls, CI status + one workflow
        # + the README's text.
        assert meter.count == 10
