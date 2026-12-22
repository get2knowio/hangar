"""Spec 004 / #204 — adapters report what they evaluated and why each unknown is unknown.

Driven through the real GitHub and Gitea adapters against mocked HTTP APIs. The evaluated set
of an actual interrogation must equal the adapter's declared inventory (``OBSERVATIONS`` with
``evaluated=True``), so the docs and the behavior cannot drift apart.
"""

from __future__ import annotations

import httpx
import respx

from hangar.domain.models import Capability, UnknownReason
from hangar.providers.gitea import detection as gitea_detection
from hangar.providers.gitea.adapter import GiteaAdapter
from hangar.providers.github import detection as github_detection
from hangar.providers.github.adapter import GitHubAdapter
from tests.integration import test_gitea_interrogate as gt
from tests.integration import test_github_live as gh

GH = gh.API


def _declared(table: dict) -> set[str]:
    return {cid for cid, obs in table.items() if obs.evaluated}


def _conn():
    """An App connection with an installation id of its own.

    githubkit caches installation tokens process-wide by app + installation; sharing
    test_github_live's id would leave a cached token behind and make that module's
    "token endpoint was called" assertion order-dependent.
    """
    conn = gh._app_connection(gh._rsa_pem())
    conn.installation_id = 9004
    return conn


@respx.mock(base_url=GH, assert_all_called=False)
async def test_github_evaluated_set_matches_declared_inventory(respx_mock) -> None:
    gh._routes(respx_mock, httpx.Response(200, headers={"ETag": '"e1"'}, json=gh._REPO_JSON))
    repo = await GitHubAdapter().interrogate(_conn(), "hangar")
    assert repo is not None
    assert set(repo.evaluated or []) == _declared(github_detection.OBSERVATIONS)
    # Every unknown carries a reason. No workflows and no runs is no CI configured: a
    # determinable fail with its own evidence, not an unknown (#275).
    assert set(repo.unknown_reasons) == set(repo.unknowns)
    assert "ci_workflow_green" in repo.fails and "ci_workflow_green" not in repo.unknown_reasons
    assert repo.check_details["ci_workflow_green"].startswith("No workflows in .github/workflows")


@respx.mock(base_url=GH, assert_all_called=False)
async def test_github_missing_capabilities_are_missing_permission(respx_mock) -> None:
    conn = _conn()
    conn.granted_capabilities = {Capability.read_settings}
    gh._routes(respx_mock, httpx.Response(200, headers={"ETag": '"e2"'}, json=gh._REPO_JSON))
    repo = await GitHubAdapter().interrogate(conn, "hangar")
    assert repo is not None
    for cid in ("readme", "dep_review", "binary_artifacts", "sbom", "dependabot_alerts", "two_fa"):
        assert repo.unknown_reasons[cid] is UnknownReason.missing_permission, cid
    # Still evaluated (the detector ran and decided it could not read) — not "not_evaluated".
    assert set(repo.evaluated or []) == _declared(github_detection.OBSERVATIONS)


@respx.mock(base_url=GH, assert_all_called=False)
async def test_github_two_fa_hidden_field_is_unknown_and_user_owner_is_unavailable(
    respx_mock,
) -> None:
    """A non-owner token sees the org without `two_factor_requirement_enabled`; that is
    unreadable (missing_permission), never a fabricated fail. A 404 org = a user account."""
    gh._routes(respx_mock, httpx.Response(200, headers={"ETag": '"e3"'}, json=gh._REPO_JSON))
    # Re-registering an identical pattern updates that route in place (ahead of the catch-all).
    respx_mock.get(f"{GH}/orgs/acme").mock(return_value=httpx.Response(200, json={"login": "acme"}))
    repo = await GitHubAdapter().interrogate(_conn(), "hangar")
    assert repo is not None
    assert "two_fa" not in repo.fails
    assert repo.unknown_reasons["two_fa"] is UnknownReason.missing_permission

    respx_mock.routes.clear()
    gh._routes(respx_mock, httpx.Response(200, headers={"ETag": '"e4"'}, json=gh._REPO_JSON))
    respx_mock.get(f"{GH}/orgs/acme").mock(return_value=httpx.Response(404, json={}))
    repo2 = await GitHubAdapter().interrogate(_conn(), "hangar")
    assert repo2 is not None
    assert repo2.unknown_reasons["two_fa"] is UnknownReason.unavailable


@respx.mock(base_url=GH, assert_all_called=False)
async def test_github_304_carries_evaluated_and_reasons_for_metadata(respx_mock) -> None:
    adapter = GitHubAdapter()
    conn = _conn()
    no_saa = {k: v for k, v in gh._REPO_JSON.items() if k != "security_and_analysis"}
    gh._routes(respx_mock, httpx.Response(200, headers={"ETag": '"m1"'}, json=no_saa))
    first = await adapter.interrogate(conn, "hangar")
    assert first is not None
    assert first.unknown_reasons["secret_scanning"] is UnknownReason.missing_permission

    respx_mock.routes.clear()
    gh._routes(respx_mock, httpx.Response(304))
    second = await adapter.interrogate(conn, "hangar", previous=first)
    assert second is not None
    assert second.unknown_reasons["secret_scanning"] is UnknownReason.missing_permission
    assert set(second.evaluated or []) == set(first.evaluated or [])


@respx.mock(base_url=gt.API, assert_all_called=False)
async def test_gitea_reasons_distinguish_platform_gaps_from_unwired_reads(respx_mock) -> None:
    gt._routes(respx_mock, protection=httpx.Response(200, json={"branch_name": "main"}))
    repo = await GiteaAdapter().interrogate(gt._connection(), "hangar")
    assert repo is not None
    assert set(repo.evaluated or []) == _declared(gitea_detection.OBSERVATIONS)
    for cid in gt._GITHUB_ONLY:
        assert repo.unknown_reasons[cid] is UnknownReason.unavailable, cid
    for cid in ("binary_artifacts", "signed_commits"):
        assert repo.unknown_reasons[cid] is UnknownReason.not_evaluated, cid
        assert cid not in (repo.evaluated or [])
