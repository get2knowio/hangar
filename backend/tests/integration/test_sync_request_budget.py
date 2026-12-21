"""Issue #226 — fewer provider requests per repository, with the same determinations.

Three reads are saved, and each is only saved where the answer it would have given is already
known:

* **signed_commits (GitHub)** comes from ``required_signatures.enabled`` in the branch
  protection body; an unprotected branch (protection 404) cannot require signatures. The
  dedicated ``…/protection/required_signatures`` read is made only when the body does not say.
* **A repository with no tree** (no readable head commit, or an unreadable tree) settles its
  ~50 per-path file reads with ONE root-directory read when that read is decisive: a 404 or
  an empty listing means every path is absent, a 403 means every path is unreadable. A
  non-empty root listing settles nothing, and the paths are read one by one as before.
* **Gitea** remembers the head tree and file texts by SHA (it sends no ETags) and takes
  ``topics`` from the repository body when the body carries them.

Every saving is asserted together with the snapshot it produces, against the snapshot the old
read path produces for the same repository.
"""

from __future__ import annotations

import base64

import httpx
import pytest
import respx

from hangar.domain.models import Capability, ProviderConnection, Repo, UnknownReason
from hangar.providers.base import metered
from hangar.providers.gitea.adapter import GiteaAdapter
from hangar.providers.github.adapter import GitHubAdapter

API = "https://api.github.com"
HEAD = "c0ffee" + "0" * 34
_REPO = {"name": "hangar", "id": 1, "default_branch": "main", "description": "d", "topics": ["t"]}
_PROTECTION = f"{API}/repos/acme/hangar/branches/main/protection"
_SIGNATURES = f"{_PROTECTION}/required_signatures"
# File checks a repository with no files fails (each is a candidate-path presence check).
_FILE_FAILS = {"readme", "security_md", "contributing", "codeowners", "lockfile"}


def _conn(**over) -> ProviderConnection:
    data = dict(
        id="gh-budget",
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


def _github(mock: respx.MockRouter, *, head: httpx.Response | None = None) -> None:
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


def _catch_all(mock: respx.MockRouter) -> None:
    mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))


def _paths(mock: respx.MockRouter) -> list[str]:
    return [c.request.url.path for c in mock.calls]


def _determinations(repo: Repo) -> tuple:
    return (sorted(repo.fails), dict(repo.unknown_reasons), sorted(repo.evaluated))


# ------------------------------------------------------------------ signed_commits (GitHub)
@pytest.mark.parametrize(
    ("protection", "signatures", "expect", "dedicated_read"),
    [
        # The body states it: no second read, either way.
        (
            httpx.Response(200, json={"url": "x", "required_signatures": {"enabled": True}}),
            None,
            "pass",
            False,
        ),
        (
            httpx.Response(200, json={"url": "x", "required_signatures": {"enabled": False}}),
            None,
            "fail",
            False,
        ),
        # Unprotected: cannot require signatures (the dedicated endpoint would 404 → fail).
        (httpx.Response(404, json={"message": "Branch not protected"}), None, "fail", False),
        # The body does not say: the dedicated endpoint decides, as before.
        (
            httpx.Response(200, json={"url": "x"}),
            httpx.Response(200, json={"enabled": True}),
            "pass",
            True,
        ),
        (
            httpx.Response(200, json={"url": "x", "required_signatures": {"enabled": "yes"}}),
            httpx.Response(200, json={"enabled": False}),
            "fail",
            True,
        ),
        # A forbidden protection read proves nothing about signatures: read them; 403 → unknown.
        (
            httpx.Response(403, json={"message": "Forbidden"}),
            httpx.Response(403, json={"message": "Forbidden"}),
            "unknown",
            True,
        ),
        (
            httpx.Response(403, json={"message": "Forbidden"}),
            httpx.Response(200, json={"enabled": True}),
            "pass",
            True,
        ),
    ],
)
@respx.mock(base_url=API, assert_all_called=False)
async def test_signed_commits_comes_from_the_protection_body_when_it_says(
    respx_mock, protection, signatures, expect, dedicated_read
) -> None:
    _github(respx_mock)
    respx_mock.get(_PROTECTION).mock(return_value=protection)
    sig_route = respx_mock.get(_SIGNATURES).mock(
        return_value=signatures or httpx.Response(404, json={"message": "Not Found"})
    )
    _catch_all(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and "signed_commits" in repo.evaluated
    assert sig_route.called is dedicated_read
    if expect == "pass":
        assert "signed_commits" not in repo.fails + repo.unknowns
    elif expect == "fail":
        assert "signed_commits" in repo.fails
    else:
        assert repo.unknown_reasons["signed_commits"] is UnknownReason.missing_permission
    # branch_protection itself is decided exactly as before.
    if protection.status_code == 404:
        assert "branch_protection" in repo.fails
    elif protection.status_code == 403:
        assert repo.unknown_reasons["branch_protection"] is UnknownReason.missing_permission
    else:
        assert "branch_protection" not in repo.fails + repo.unknowns


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_revalidated_protection_body_still_answers_signed_commits(respx_mock) -> None:
    """A 304 on the protection read answers signed_commits from the remembered projection:
    the next cycle reaches the same determination with no signatures read."""
    _github(respx_mock)
    respx_mock.get(_PROTECTION).mock(
        side_effect=[
            httpx.Response(
                200,
                headers={"ETag": '"p1"'},
                json={"url": "x", "required_signatures": {"url": "y", "enabled": True}},
            ),
            httpx.Response(304, headers={"ETag": '"p1"'}),
        ]
    )
    sig_route = respx_mock.get(_SIGNATURES).mock(return_value=httpx.Response(404))
    _catch_all(respx_mock)
    adapter = GitHubAdapter()

    first = await adapter.interrogate(_conn(), "hangar")
    second = await adapter.interrogate(_conn(), "hangar", previous=first)

    assert first is not None and second is not None
    assert "signed_commits" not in first.fails + first.unknowns
    assert "signed_commits" not in second.fails + second.unknowns
    assert not sig_route.called


# -------------------------------------------------------- no tree: one root read (GitHub)
def _root_listing_files() -> httpx.Response:
    return httpx.Response(200, json=[{"type": "file", "name": "a.py", "path": "a.py"}])


@pytest.mark.parametrize(
    ("head", "root", "per_path"),
    [
        # No head commit, root 404 (an empty repository or a missing branch): every path
        # read would 404 → absent.
        (
            httpx.Response(404, json={"message": "Not Found"}),
            httpx.Response(404, json={"message": "Not Found"}),
            httpx.Response(404, json={"message": "Not Found"}),
        ),
        # An empty root listing: nothing lives under it → absent.
        (
            httpx.Response(404, json={"message": "Not Found"}),
            httpx.Response(200, json=[]),
            httpx.Response(404, json={"message": "Not Found"}),
        ),
        # Contents forbidden for the token: every path read would 403 → unknown.
        (
            httpx.Response(403, json={"message": "Forbidden"}),
            httpx.Response(403, json={"message": "Forbidden"}),
            httpx.Response(403, json={"message": "Forbidden"}),
        ),
    ],
    ids=["root-404", "root-empty", "root-403"],
)
@respx.mock(base_url=API, assert_all_called=False)
async def test_a_decisive_root_read_settles_every_path_with_the_per_path_answer(
    respx_mock, head, root, per_path
) -> None:
    """The settled snapshot equals the one the ~50 per-path reads produce for the same
    repository (measured here by forcing them with a non-empty root listing)."""
    _github(respx_mock, head=head)
    respx_mock.get(f"{API}/repos/acme/hangar/contents").mock(return_value=root)
    respx_mock.get(url__regex=r".*/repos/acme/hangar/contents/.+").mock(return_value=per_path)
    _catch_all(respx_mock)
    with metered() as settled_meter:
        settled = await GitHubAdapter().interrogate(_conn(), "hangar")
    contents = [p for p in _paths(respx_mock) if "/contents" in p]
    assert contents == ["/repos/acme/hangar/contents"]  # one read, no per-path probe

    respx_mock.reset()
    respx_mock.routes.clear()
    _github(respx_mock, head=head)
    respx_mock.get(f"{API}/repos/acme/hangar/contents").mock(return_value=_root_listing_files())
    respx_mock.get(url__regex=r".*/repos/acme/hangar/contents/.+").mock(return_value=per_path)
    _catch_all(respx_mock)
    with metered() as probed_meter:
        probed = await GitHubAdapter().interrogate(_conn(), "hangar")
    probes = [p for p in _paths(respx_mock) if "/contents/" in p]
    # The per-path path really ran (a 403 stops each check at its first candidate).
    assert len(probes) > 20

    assert settled is not None and probed is not None
    assert _determinations(settled) == _determinations(probed)
    assert settled.suppressions == probed.suppressions == {}
    if per_path.status_code == 403:
        assert all(
            settled.unknown_reasons[c] is UnknownReason.missing_permission for c in _FILE_FAILS
        )
        assert not _FILE_FAILS & set(settled.fails)  # never a fabricated fail
    else:
        assert _FILE_FAILS <= set(settled.fails)
    # Both runs read the root once; the per-path reads are exactly what was saved.
    assert probed_meter.count - settled_meter.count == len(probes)


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_root_listing_with_entries_settles_nothing(respx_mock) -> None:
    """A non-empty root says files exist: each path is read (unpinned, with no head)."""
    _github(respx_mock, head=httpx.Response(404, json={"message": "Not Found"}))
    respx_mock.get(f"{API}/repos/acme/hangar/contents").mock(return_value=_root_listing_files())
    respx_mock.get(f"{API}/repos/acme/hangar/contents/README.md").mock(
        return_value=httpx.Response(200, json=_b64("# hi"))
    )
    _catch_all(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and "readme" not in repo.fails + repo.unknowns
    assert "security_md" in repo.fails
    assert _paths(respx_mock).count("/repos/acme/hangar/contents") == 1  # read once, shared


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_root_read_is_pinned_to_the_head_when_only_the_tree_failed(respx_mock) -> None:
    """A readable head whose tree read fails: the root read is pinned to the head commit,
    like every other file read of the snapshot (#222)."""
    _github(respx_mock)
    respx_mock.get(url__regex=rf".*/git/trees/{HEAD}.*").mock(
        return_value=httpx.Response(404, json={"message": "Not Found"})
    )
    root = respx_mock.get(f"{API}/repos/acme/hangar/contents").mock(
        return_value=httpx.Response(200, json=[])
    )
    _catch_all(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.observed_revision == HEAD
    assert root.call_count == 1 and root.calls.last.request.url.params["ref"] == HEAD
    assert _FILE_FAILS <= set(repo.fails)
    assert not [p for p in _paths(respx_mock) if "/contents/" in p]


# ------------------------------------------------------------------------------- Gitea
GITEA_WEB = "https://gitea.example.com"
GITEA_API = f"{GITEA_WEB}/api/v1"
_WF = ".gitea/workflows/ci.yml"


def _gitea_conn(cid: str = "gitea-budget") -> ProviderConnection:
    return ProviderConnection(
        id=cid,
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


def _gitea(
    mock: respx.MockRouter,
    *,
    head: str = HEAD,
    wf_sha: str = "2" * 40,
    workflow: str = "on:\n  pull_request:\n",
    repo_body: dict | None = None,
) -> dict[str, respx.Route]:
    body = (
        repo_body
        if repo_body is not None
        else {
            "name": "hangar",
            "default_branch": "main",
            "description": "d",
            "id": 9,
            "topics": ["homelab"],
        }
    )
    mock.get(f"{GITEA_API}/repos/acme/hangar").mock(return_value=httpx.Response(200, json=body))
    mock.get(f"{GITEA_API}/repos/acme/hangar/branches/main").mock(
        return_value=httpx.Response(
            200, json={"name": "main", "commit": {"id": head, "timestamp": "2026-12-01T00:00:00Z"}}
        )
    )
    items = [
        {"path": "README.md", "mode": "100644", "type": "blob", "sha": "1" * 40},
        {"path": _WF, "mode": "100644", "type": "blob", "sha": wf_sha},
    ]
    routes = {
        "tree": mock.get(url__regex=r".*/git/trees/.*").mock(
            return_value=httpx.Response(
                200, json={"tree": items, "truncated": False, "total_count": len(items)}
            )
        ),
        "workflow": mock.get(f"{GITEA_API}/repos/acme/hangar/contents/{_WF}").mock(
            return_value=httpx.Response(200, json=_b64(workflow))
        ),
        "topics": mock.get(f"{GITEA_API}/repos/acme/hangar/topics").mock(
            return_value=httpx.Response(200, json={"topics": ["homelab"]})
        ),
        # readme_badges (#263) reads the README's text, remembered by blob SHA like the rest.
        "readme": mock.get(f"{GITEA_API}/repos/acme/hangar/contents/README.md").mock(
            return_value=httpx.Response(200, json=_b64("# hangar\n"))
        ),
    }
    mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))
    return routes


@respx.mock(assert_all_called=False)
async def test_gitea_an_unchanged_repository_reads_no_tree_and_no_file(respx_mock) -> None:
    """Gitea sends no ETags, so the saving is content addressing: the head SHA keys the tree
    and the blob SHA keys the file text. Same head → same determinations, fewer reads."""
    routes = _gitea(respx_mock)
    adapter = GiteaAdapter()

    with metered() as first_meter:
        first = await adapter.interrogate(_gitea_conn(), "hangar")
    with metered() as second_meter:
        second = await adapter.interrogate(_gitea_conn(), "hangar", previous=first)

    assert first is not None and second is not None
    assert _determinations(first) == _determinations(second)
    assert second.observed_revision == HEAD
    assert "ci_tests_on_pr" not in second.fails  # still evaluated from the remembered text
    assert routes["tree"].call_count == 1 and routes["workflow"].call_count == 1
    assert routes["readme"].call_count == 1  # an unchanged README is not read again
    assert not routes["topics"].called  # the repository body carried them
    # repo, branch, tree, protection, releases, pulls, CI status + the workflow file and the
    # README (readme_badges) …
    assert first_meter.count == 9
    # … and, unchanged: repo, branch, protection, releases, pulls, CI status.
    assert second_meter.count == 6


@respx.mock(assert_all_called=False)
async def test_gitea_a_moved_head_or_a_changed_file_is_read_again(respx_mock) -> None:
    routes = _gitea(respx_mock)
    adapter = GiteaAdapter()
    first = await adapter.interrogate(_gitea_conn(), "hangar")
    assert first is not None and "ci_tests_on_pr" not in first.fails

    # A new head whose tree names a new blob for the workflow (no pull_request trigger now).
    respx_mock.reset()
    respx_mock.routes.clear()
    new_head = "d" * 40
    routes = _gitea(respx_mock, head=new_head, wf_sha="3" * 40, workflow="on:\n  push:\n")
    second = await adapter.interrogate(_gitea_conn(), "hangar", previous=first)

    assert second is not None and second.observed_revision == new_head
    assert routes["tree"].call_count == 1 and routes["workflow"].call_count == 1
    assert routes["workflow"].calls.last.request.url.params["ref"] == new_head
    assert "ci_tests_on_pr" in second.fails  # the new text, not the remembered one


@respx.mock(assert_all_called=False)
async def test_gitea_remembered_reads_are_connection_scoped(respx_mock) -> None:
    """Two connections reading a same-named repository never share a tree or a file."""
    routes = _gitea(respx_mock)
    adapter = GiteaAdapter()
    await adapter.interrogate(_gitea_conn("gitea-a"), "hangar")
    await adapter.interrogate(_gitea_conn("gitea-b"), "hangar")
    assert routes["tree"].call_count == 2 and routes["workflow"].call_count == 2


@pytest.mark.parametrize(
    "body",
    [
        {"name": "hangar", "default_branch": "main", "description": "d", "id": 9},
        {"name": "hangar", "default_branch": "main", "description": "d", "id": 9, "topics": None},
    ],
    ids=["no-topics-key", "topics-null"],
)
@respx.mock(assert_all_called=False)
async def test_gitea_reads_topics_when_the_body_does_not_list_them(respx_mock, body) -> None:
    """An older Gitea (no ``topics`` in the body) or a body that does not carry a list: the
    topics endpoint is read, as before."""
    routes = _gitea(respx_mock, repo_body=body)
    repo = await GiteaAdapter().interrogate(_gitea_conn(), "hangar")
    assert repo is not None and routes["topics"].call_count == 1
    assert "description" not in repo.fails  # description and (read) topics both set


@respx.mock(assert_all_called=False)
async def test_gitea_an_empty_topics_list_in_the_body_fails_description(respx_mock) -> None:
    body = {"name": "hangar", "default_branch": "main", "description": "d", "id": 9, "topics": []}
    routes = _gitea(respx_mock, repo_body=body)
    repo = await GiteaAdapter().interrogate(_gitea_conn(), "hangar")
    assert repo is not None and not routes["topics"].called
    assert "description" in repo.fails


@pytest.mark.parametrize(
    ("root", "per_path"),
    [
        (
            httpx.Response(404, json={"message": "Not Found"}),
            httpx.Response(404, json={"message": "Not Found"}),
        ),
        (httpx.Response(200, json=[]), httpx.Response(404, json={"message": "Not Found"})),
        (
            httpx.Response(403, json={"message": "Forbidden"}),
            httpx.Response(403, json={"message": "Forbidden"}),
        ),
    ],
    ids=["root-404", "root-empty", "root-403"],
)
@respx.mock(assert_all_called=False)
async def test_gitea_a_headless_repository_is_settled_by_one_root_read(
    respx_mock, root, per_path
) -> None:
    """An empty Gitea repository (its branch 404s): one root read instead of a probe per
    path, with the determinations the per-path probes give."""

    def register(root_response: httpx.Response) -> None:
        respx_mock.get(f"{GITEA_API}/repos/acme/hangar").mock(
            return_value=httpx.Response(
                200,
                json={
                    "name": "hangar",
                    "default_branch": "main",
                    "description": "d",
                    "id": 9,
                    "topics": ["t"],
                },
            )
        )
        respx_mock.get(f"{GITEA_API}/repos/acme/hangar/contents").mock(return_value=root_response)
        respx_mock.get(url__regex=r".*/repos/acme/hangar/contents/.+").mock(return_value=per_path)
        respx_mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))

    register(root)
    with metered() as meter:
        settled = await GiteaAdapter().interrogate(_gitea_conn(), "hangar")
    assert [p for p in _paths(respx_mock) if "/contents" in p] == [
        "/api/v1/repos/acme/hangar/contents"
    ]
    # repo, branch (404), root, protection, latest release, pulls, CI status — was 68.
    assert meter.count == 7

    respx_mock.reset()
    respx_mock.routes.clear()
    register(httpx.Response(200, json=[{"type": "file", "name": "a.py", "path": "a.py"}]))
    probed = await GiteaAdapter().interrogate(_gitea_conn(), "hangar")
    assert len([p for p in _paths(respx_mock) if "/contents/" in p]) > 20

    assert settled is not None and probed is not None
    assert _determinations(settled) == _determinations(probed)
    if per_path.status_code == 403:
        assert not _FILE_FAILS & set(settled.fails)
    else:
        assert _FILE_FAILS <= set(settled.fails)
