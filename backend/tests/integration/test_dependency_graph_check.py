"""`dependency_graph` (#110): is the GitHub dependency graph the dependency-review action needs
actually on? Decided from the compare endpoint the action itself calls, against respx-mocked
GitHub responses. The 403 cases are the honest-state core: a refusal is a fail only on a
public, non-fork repo and only when GitHub's message names the feature; everywhere else it is
`unknown`, never a guessed fail."""

from __future__ import annotations

import httpx
import pytest
import respx

from hangar.domain.checks import CATALOG
from hangar.domain.models import (
    Capability,
    ProviderConnection,
    RemediationTier,
    Repo,
)
from hangar.providers.github.adapter import GitHubAdapter
from hangar.providers.github.detection import _names_dependency_graph, _public_source

API = "https://api.github.com"
SHA = "a" * 40
COMPARE = f"{API}/repos/acme/svc/dependency-graph/compare/{SHA}...{SHA}"

# The refusal the dependency-review action surfaces when the graph is off (#110).
GRAPH_OFF = {
    "message": (
        "Dependency review is not supported on this repository. Please ensure that "
        "Dependency graph is enabled, see https://github.com/acme/svc/settings/security_analysis"
    )
}
PERMISSION_REFUSED = {"message": "Resource not accessible by integration"}


def _conn(cid: str = "gh-a", caps: set[Capability] | None = None) -> ProviderConnection:
    return ProviderConnection(
        id=cid,
        label="gh:acme",
        provider_type="github",
        scope="org",
        auth_mode="PAT",
        granted_capabilities=caps if caps is not None else {Capability.read_files},
        has_credential=True,
        token="ghp_test",
    )


def _repo_json(*, private: bool = False, fork: bool = False) -> dict:
    return {
        "name": "svc",
        "default_branch": "main",
        "description": "d",
        "topics": ["t"],
        "license": {"spdx_id": "MIT"},
        "private": private,
        "fork": fork,
    }


def _routes(
    mock: respx.MockRouter,
    compare: httpx.Response | None,
    *,
    repo: httpx.Response | None = None,
    head: httpx.Response | None = None,
) -> respx.Route | None:
    mock.get(f"{API}/repos/acme/svc").mock(
        return_value=repo or httpx.Response(200, headers={"ETag": '"r1"'}, json=_repo_json())
    )
    mock.get(f"{API}/repos/acme/svc/commits/main").mock(
        return_value=head
        or httpx.Response(
            200,
            json={"sha": SHA, "commit": {"committer": {"date": "2026-12-01T00:00:00Z"}}},
        )
    )
    route = None
    if compare is not None:
        route = mock.get(COMPARE).mock(return_value=compare)
    mock.get(url__regex=r".*/repos/acme/svc/pulls.*").mock(
        return_value=httpx.Response(200, json=[])
    )
    mock.get(url__regex=r".*/repos/acme/svc/actions/runs.*").mock(
        return_value=httpx.Response(200, json={"workflow_runs": []})
    )
    mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))
    return route


def _state(repo: Repo) -> str:
    assert "dependency_graph" in (repo.evaluated or [])
    if "dependency_graph" in repo.fails:
        assert "dependency_graph" not in repo.unknowns
        return "fail"
    if "dependency_graph" in repo.unknowns:
        return f"unknown:{repo.unknown_reasons['dependency_graph'].value}"
    return "pass"


def test_catalog_entry_is_a_supply_chain_link_tier_check() -> None:
    check = CATALOG["dependency_graph"]
    assert check.group == "Supply chain"
    assert check.label == "Dependency graph enabled"
    # No REST write reliably enables the graph per repo: a settings_patch would report a
    # false success, so the native tier is a deep link.
    assert check.tier is RemediationTier.link


@respx.mock(assert_all_called=False)
async def test_graph_answering_is_a_pass_read_at_the_head_commit(respx_mock) -> None:
    route = _routes(respx_mock, httpx.Response(200, json=[]))
    repo = await GitHubAdapter().interrogate(_conn(), "svc")
    assert repo is not None
    assert _state(repo) == "pass"
    assert route is not None and route.call_count == 1  # head...head, pinned to the SHA


@respx.mock(assert_all_called=False)
async def test_graph_off_on_a_public_non_fork_repo_fails(respx_mock) -> None:
    _routes(respx_mock, httpx.Response(403, json=GRAPH_OFF))
    repo = await GitHubAdapter().interrogate(_conn(), "svc")
    assert repo is not None
    assert _state(repo) == "fail"


@pytest.mark.parametrize(("private", "fork"), [(True, False), (False, True), (True, True)])
@respx.mock(assert_all_called=False)
async def test_the_same_refusal_on_a_private_or_forked_repo_is_unknown(
    respx_mock, private: bool, fork: bool
) -> None:
    """GitHub refuses compare on a private repo without Advanced Security, and on a fork,
    with the same message: the graph may be on, so the honest answer is unknown."""
    _routes(
        respx_mock,
        httpx.Response(403, json=GRAPH_OFF),
        repo=httpx.Response(200, json=_repo_json(private=private, fork=fork)),
    )
    repo = await GitHubAdapter().interrogate(_conn(), "svc")
    assert repo is not None
    assert _state(repo) == "unknown:undeterminable"


@respx.mock(assert_all_called=False)
async def test_a_permission_refusal_is_missing_permission_not_a_fail(respx_mock) -> None:
    _routes(respx_mock, httpx.Response(403, json=PERMISSION_REFUSED))
    repo = await GitHubAdapter().interrogate(_conn(), "svc")
    assert repo is not None
    assert _state(repo) == "unknown:missing_permission"


@respx.mock(assert_all_called=False)
async def test_a_403_without_a_readable_message_is_not_a_fail(respx_mock) -> None:
    _routes(respx_mock, httpx.Response(403, text="<html>forbidden</html>"))
    repo = await GitHubAdapter().interrogate(_conn(), "svc")
    assert repo is not None
    assert _state(repo) == "unknown:missing_permission"


@respx.mock(assert_all_called=False)
async def test_without_file_reads_it_is_missing_permission_and_not_read(respx_mock) -> None:
    route = _routes(respx_mock, httpx.Response(200, json=[]))
    repo = await GitHubAdapter().interrogate(_conn(caps=set()), "svc")
    assert repo is not None
    assert _state(repo) == "unknown:missing_permission"
    assert route is not None and not route.called


@respx.mock(assert_all_called=False)
async def test_a_404_is_undeterminable(respx_mock) -> None:
    _routes(respx_mock, httpx.Response(404, json={"message": "Not Found"}))
    repo = await GitHubAdapter().interrogate(_conn(), "svc")
    assert repo is not None
    assert _state(repo) == "unknown:undeterminable"


@respx.mock(assert_all_called=False)
async def test_an_unexpected_body_is_undeterminable(respx_mock) -> None:
    _routes(respx_mock, httpx.Response(200, json={"unexpected": True}))
    repo = await GitHubAdapter().interrogate(_conn(), "svc")
    assert repo is not None
    assert _state(repo) == "unknown:undeterminable"


@respx.mock(assert_all_called=False)
async def test_an_empty_default_branch_is_undeterminable_and_not_compared(respx_mock) -> None:
    route = _routes(
        respx_mock,
        httpx.Response(200, json=[]),
        head=httpx.Response(409, json={"message": "Git Repository is empty."}),
    )
    repo = await GitHubAdapter().interrogate(_conn(), "svc")
    assert repo is not None
    assert _state(repo) == "unknown:undeterminable"
    assert route is not None and not route.called


@respx.mock(assert_all_called=False)
async def test_a_repo_304_keeps_the_visibility_of_the_last_full_read(respx_mock) -> None:
    """A 304 on the repo resource says its body — visibility included — is unchanged, so a
    graph-off refusal still fails on the next poll instead of flapping to unknown."""
    adapter = GitHubAdapter()
    conn = _conn()
    _routes(respx_mock, httpx.Response(403, json=GRAPH_OFF))
    first = await adapter.interrogate(conn, "svc")
    assert first is not None and _state(first) == "fail"

    respx_mock.reset()
    respx_mock.routes.clear()
    _routes(
        respx_mock,
        httpx.Response(403, json=GRAPH_OFF),
        repo=httpx.Response(304, headers={"ETag": '"r1"'}),
    )
    second = await adapter.interrogate(conn, "svc", previous=first)
    assert second is not None
    assert _state(second) == "fail"


@respx.mock(assert_all_called=False)
async def test_a_repo_304_with_no_remembered_visibility_is_unknown(respx_mock) -> None:
    adapter = GitHubAdapter()
    conn = _conn()
    adapter._etags[(conn.id, "/repos/acme/svc")] = '"r1"'  # an ETag from a previous process
    _routes(
        respx_mock,
        httpx.Response(403, json=GRAPH_OFF),
        repo=httpx.Response(304, headers={"ETag": '"r1"'}),
    )
    previous = Repo(
        id="svc",
        connection_id=conn.id,
        fails=[],
        unknowns=[],
        evaluated=["default_branch", "description", "license", "secret_scanning"],
    )
    repo = await adapter.interrogate(conn, "svc", previous=previous)
    assert repo is not None
    assert _state(repo) == "unknown:undeterminable"


@respx.mock(assert_all_called=False)
async def test_visibility_is_connection_scoped(respx_mock) -> None:
    """The same repo name under two connections is two repos: one connection's public repo
    must not make another connection's private same-named repo fail."""
    adapter = GitHubAdapter()
    _routes(respx_mock, httpx.Response(403, json=GRAPH_OFF))
    public = await adapter.interrogate(_conn("gh-public"), "svc")
    assert public is not None and _state(public) == "fail"

    respx_mock.reset()
    respx_mock.routes.clear()
    _routes(
        respx_mock,
        httpx.Response(403, json=GRAPH_OFF),
        repo=httpx.Response(200, headers={"ETag": '"p1"'}, json=_repo_json(private=True)),
    )
    private = await adapter.interrogate(_conn("gh-private"), "svc")
    assert private is not None and _state(private) == "unknown:undeterminable"
    assert adapter._repo_public_source == {
        ("gh-public", "svc"): True,
        ("gh-private", "svc"): False,
    }


@respx.mock(assert_all_called=False)
async def test_a_revalidated_compare_answers_from_memory(respx_mock) -> None:
    """The compare read is conditional: a 304 on the next poll reuses the remembered answer
    (the request budget of #226) and still reads as a pass."""
    adapter = GitHubAdapter()
    conn = _conn()
    route = _routes(respx_mock, httpx.Response(200, headers={"ETag": '"c1"'}, json=[]))
    first = await adapter.interrogate(conn, "svc")
    assert first is not None and _state(first) == "pass"
    assert route is not None
    route.mock(return_value=httpx.Response(304, headers={"ETag": '"c1"'}))
    second = await adapter.interrogate(conn, "svc", previous=first)
    assert second is not None and _state(second) == "pass"
    assert route.calls.last.request.headers.get("if-none-match") == '"c1"'


def test_deep_link_goes_to_the_security_analysis_settings() -> None:
    url = GitHubAdapter().deep_link(
        _conn(), Repo(id="svc", connection_id="gh-a"), "dependency_graph"
    )
    assert url == "https://github.com/acme/svc/settings/security_analysis"


@pytest.mark.parametrize(
    ("message", "names_it"),
    [
        (GRAPH_OFF["message"], True),
        ("Dependency review is not supported on this repository.", True),
        ("The dependency graph is disabled for this repository.", True),
        (PERMISSION_REFUSED["message"], False),
        ("Must have admin rights to Repository.", False),
        ("", False),
    ],
)
def test_only_a_refusal_naming_the_feature_counts(message: str, names_it: bool) -> None:
    assert _names_dependency_graph(message) is names_it


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"private": False, "fork": False}, True),
        ({"private": True, "fork": False}, False),
        ({"private": False, "fork": True}, False),
        ({"private": False}, None),  # the body does not say: never assumed public
        ({"private": "no", "fork": False}, None),
    ],
)
def test_public_source_needs_both_facts(body: dict, expected: bool | None) -> None:
    assert _public_source(body) is expected
