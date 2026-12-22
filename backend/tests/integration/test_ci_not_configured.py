"""#275 — a repository with no CI fails ``ci_workflow_green``; an unread one stays unknown.

``ci_workflow_green`` ("Default-branch CI is failing or not configured") applies to every
repository (spec 018 left it universal). When the workflow directory was read and holds no
workflow, and the default branch has no CI result at all, no CI is configured: a fail with
repo-specific evidence, on both adapters. Whenever a read could not settle that — the workflow
listing or the runs/status read refused or unusable, a run still in progress, workflows that
have not run yet, no file grant — it stays ``unknown`` (Constitution VIII: never a fail for what
went unread). Driven through the real adapters against respx-mocked APIs.
"""

from __future__ import annotations

import httpx
import respx

from hangar.domain.checks import CATALOG
from hangar.domain.models import Capability, Determination, UnknownReason
from hangar.domain.policy import evidence_for
from hangar.providers.gitea.adapter import GiteaAdapter
from hangar.providers.github.adapter import GitHubAdapter
from tests.integration import test_check_applicability as ca

CHECK = "ci_workflow_green"
GH_EVIDENCE = "No workflows in .github/workflows and no Actions run on the default branch"
GITEA_EVIDENCE = (
    "No workflows in .gitea/workflows or .github/workflows and no commit status on the default "
    "branch"
)
API = ca.API
GITEA_API = ca.GITEA_API


def _runs(mock: respx.MockRouter, response: httpx.Response) -> None:
    # Re-registering the same pattern replaces the route ``ca._github`` registered.
    mock.get(url__regex=r".*/repos/acme/hangar/actions/runs.*").mock(return_value=response)


def _no_ci(repo) -> None:  # noqa: ANN001
    assert CHECK in repo.fails and CHECK not in repo.unknowns
    assert ca._det(repo, CHECK) == (Determination.fail, None)


def _unknown(repo) -> None:  # noqa: ANN001
    assert CHECK not in repo.fails
    assert repo.unknown_reasons.get(CHECK) is UnknownReason.undeterminable
    assert CHECK not in repo.check_details


# ---------------------------------------------------------------------------------- GitHub
@respx.mock(base_url=API, assert_all_called=False)
async def test_github_no_workflows_and_no_runs_is_a_fail_with_evidence(respx_mock) -> None:
    ca._github(respx_mock, tree=["README.md"])  # a complete tree with no .github/workflows
    ca._fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(ca._conn(), "hangar")

    assert repo is not None
    _no_ci(repo)
    assert repo.check_details[CHECK] == GH_EVIDENCE
    assert evidence_for(repo, CHECK, Determination.fail) == GH_EVIDENCE
    # Still universal: applies, scored, not a fact-gated check (spec 018, owner's decision).
    assert CATALOG.get(CHECK).applies_when is None


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_no_workflows_from_the_directory_listing_is_a_fail(respx_mock) -> None:
    # A truncated tree cannot settle the directory; the listing then answers 404 (no directory).
    ca._github(respx_mock, tree=["README.md"], truncated=True)
    ca._fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(ca._conn(), "hangar")

    assert repo is not None
    _no_ci(repo)
    assert repo.check_details[CHECK] == GH_EVIDENCE


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_unreadable_workflow_listing_stays_unknown(respx_mock) -> None:
    ca._github(respx_mock, tree=["README.md"], truncated=True)
    respx_mock.get(f"{API}/repos/acme/hangar/contents/.github/workflows").mock(
        return_value=httpx.Response(403, json={"message": "Forbidden"})
    )
    ca._fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(ca._conn(), "hangar")

    assert repo is not None
    _unknown(repo)


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_unusable_workflow_listing_stays_unknown(respx_mock) -> None:
    # The path answered, but not with a directory listing: nothing was listed.
    ca._github(respx_mock, tree=["README.md"], truncated=True)
    respx_mock.get(f"{API}/repos/acme/hangar/contents/.github/workflows").mock(
        return_value=httpx.Response(200, json={"type": "file", "name": "workflows"})
    )
    ca._fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(ca._conn(), "hangar")

    assert repo is not None
    _unknown(repo)


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_unreadable_runs_with_no_workflows_stays_unknown(respx_mock) -> None:
    ca._github(respx_mock, tree=["README.md"])
    _runs(respx_mock, httpx.Response(403, json={"message": "Forbidden"}))
    ca._fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(ca._conn(), "hangar")

    assert repo is not None
    _unknown(repo)


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_without_a_file_grant_stays_unknown(respx_mock) -> None:
    ca._github(respx_mock, tree=["README.md"])
    ca._fallback(respx_mock)
    grants = ca.ALL_GRANTS - {Capability.read_files}

    repo = await GitHubAdapter().interrogate(ca._conn(grants=grants), "hangar")

    assert repo is not None
    _unknown(repo)


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_workflows_without_a_run_yet_stay_unknown(respx_mock) -> None:
    # Unchanged: CI is configured but there is no result to judge.
    ca._github(respx_mock, tree=["README.md", ".github/workflows/ci.yml"])
    ca._fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(ca._conn(), "hangar")

    assert repo is not None
    _unknown(repo)


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_no_workflows_and_a_run_in_progress_stays_unknown(respx_mock) -> None:
    ca._github(respx_mock, tree=["README.md"])
    _runs(respx_mock, httpx.Response(200, json={"workflow_runs": [{"conclusion": None}]}))
    ca._fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(ca._conn(), "hangar")

    assert repo is not None
    _unknown(repo)


@respx.mock(base_url=API, assert_all_called=False)
async def test_github_workflows_with_runs_are_unchanged(respx_mock) -> None:
    ca._github(respx_mock, tree=["README.md", ".github/workflows/ci.yml"])
    _runs(respx_mock, httpx.Response(200, json={"workflow_runs": [{"conclusion": "success"}]}))
    ca._fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(ca._conn(), "hangar")
    assert repo is not None
    assert CHECK not in repo.fails and CHECK not in repo.unknowns
    assert ca._det(repo, CHECK) == (Determination.verified_pass, None)

    respx_mock.routes.clear()
    ca._github(respx_mock, tree=["README.md", ".github/workflows/ci.yml"])
    _runs(respx_mock, httpx.Response(200, json={"workflow_runs": [{"conclusion": "failure"}]}))
    ca._fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(ca._conn(cid="gh-b"), "hangar")
    assert repo is not None
    assert CHECK in repo.fails and CHECK not in repo.check_details
    assert evidence_for(repo, CHECK, Determination.fail) == CATALOG.get(CHECK).evidence_fail


# ----------------------------------------------------------------------------------- Gitea
_EMPTY_STATUS = httpx.Response(200, json={"state": "", "statuses": None, "total_count": 0})


def _gitea(
    mock: respx.MockRouter,
    *,
    tree: list[str],
    status: httpx.Response | None,
    truncated: bool = False,
    listing: httpx.Response | None = None,
) -> None:
    base = f"{GITEA_API}/repos/acme/hangar"
    if status is not None:
        mock.get(f"{base}/commits/main/status").mock(return_value=status)
    if listing is not None:
        for wf_dir in (".gitea/workflows", ".github/workflows"):
            mock.get(f"{base}/contents/{wf_dir}").mock(return_value=listing)
    ca._gitea(mock, tree=tree)  # specific routes above win (first match)
    if truncated:
        # Re-registering ``ca._gitea``'s identical tree pattern updates that route in place,
        # ahead of its catch-all.
        mock.get(url__regex=rf".*/git/trees/{ca.HEAD}.*").mock(
            return_value=httpx.Response(
                200, json={"tree": [ca._blob(p) for p in tree], "truncated": True}
            )
        )


@respx.mock(assert_all_called=False)
async def test_gitea_no_workflows_and_no_status_is_a_fail_with_evidence(respx_mock) -> None:
    _gitea(respx_mock, tree=["README.md"], status=_EMPTY_STATUS)

    repo = await GiteaAdapter().interrogate(ca._gitea_conn(), "hangar")

    assert repo is not None
    _no_ci(repo)
    assert repo.check_details[CHECK] == GITEA_EVIDENCE
    assert evidence_for(repo, CHECK, Determination.fail) == GITEA_EVIDENCE


@respx.mock(assert_all_called=False)
async def test_gitea_no_workflows_from_the_directory_listings_is_a_fail(respx_mock) -> None:
    _gitea(respx_mock, tree=["README.md"], status=_EMPTY_STATUS, truncated=True)

    repo = await GiteaAdapter().interrogate(ca._gitea_conn(), "hangar")

    assert repo is not None
    _no_ci(repo)


@respx.mock(assert_all_called=False)
async def test_gitea_unreadable_workflow_listing_stays_unknown(respx_mock) -> None:
    _gitea(
        respx_mock,
        tree=["README.md"],
        status=_EMPTY_STATUS,
        truncated=True,
        listing=httpx.Response(403, json={"message": "Forbidden"}),
    )

    repo = await GiteaAdapter().interrogate(ca._gitea_conn(), "hangar")

    assert repo is not None
    _unknown(repo)


@respx.mock(assert_all_called=False)
async def test_gitea_unreadable_status_with_no_workflows_stays_unknown(respx_mock) -> None:
    _gitea(respx_mock, tree=["README.md"], status=None)  # the status read 404s

    repo = await GiteaAdapter().interrogate(ca._gitea_conn(), "hangar")

    assert repo is not None
    _unknown(repo)


@respx.mock(assert_all_called=False)
async def test_gitea_pending_status_with_no_workflows_stays_unknown(respx_mock) -> None:
    # An external CI reported on the head: CI is configured, its result is not in yet.
    pending = httpx.Response(
        200, json={"state": "pending", "statuses": [{"state": "pending"}], "total_count": 1}
    )
    _gitea(respx_mock, tree=["README.md"], status=pending)

    repo = await GiteaAdapter().interrogate(ca._gitea_conn(), "hangar")

    assert repo is not None
    _unknown(repo)


@respx.mock(assert_all_called=False)
async def test_gitea_workflows_without_a_status_yet_stay_unknown(respx_mock) -> None:
    _gitea(respx_mock, tree=["README.md", ".gitea/workflows/ci.yml"], status=_EMPTY_STATUS)

    repo = await GiteaAdapter().interrogate(ca._gitea_conn(), "hangar")

    assert repo is not None
    _unknown(repo)


@respx.mock(assert_all_called=False)
async def test_gitea_workflows_with_a_status_are_unchanged(respx_mock) -> None:
    tree = ["README.md", ".gitea/workflows/ci.yml"]
    _gitea(respx_mock, tree=tree, status=httpx.Response(200, json={"state": "success"}))
    repo = await GiteaAdapter().interrogate(ca._gitea_conn(), "hangar")
    assert repo is not None
    assert CHECK not in repo.fails and CHECK not in repo.unknowns

    respx_mock.routes.clear()
    _gitea(respx_mock, tree=tree, status=httpx.Response(200, json={"state": "failure"}))
    repo = await GiteaAdapter().interrogate(ca._gitea_conn(), "hangar")
    assert repo is not None
    assert CHECK in repo.fails and CHECK not in repo.check_details
