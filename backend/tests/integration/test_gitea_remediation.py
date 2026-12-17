"""Gitea PR-first remediation against a mocked Gitea REST API.

A correction opens a pull request on a fresh ``hangar/<check>`` branch and never pushes or
force-pushes the default branch (Constitution II / FR-014); a second call for the same
(repo, check) surfaces the existing open PR instead of duplicating it (FR-015).
"""

from __future__ import annotations

import json

import pytest
import respx

from hangar.domain.models import Capability, ProviderConnection, RemediationKind, Repo
from hangar.providers.base import CorrectionRequest
from hangar.providers.gitea.adapter import GiteaAdapter
from tests.integration.remediation_fakes import FakeGitea

WEB = "https://gitea.example.com"
API = f"{WEB}/api/v1"


def _writable_conn() -> ProviderConnection:
    return ProviderConnection(
        id="gitea",
        label="gitea:acme",
        provider_type="gitea",
        scope="org",
        auth_mode="Scoped token",
        base_url=WEB,
        owner="acme",
        granted_capabilities={
            Capability.open_pull_request,
            Capability.read_files,
            Capability.deep_link,
        },
        has_credential=True,
        token="pat-secret",
    )


def _req(check: str = "license", label: str = "LICENSE present") -> CorrectionRequest:
    repo = Repo(id="hangar", connection_id="gitea", default_branch="main")
    return CorrectionRequest(
        repo=repo, check_id=check, check_label=label, kind=RemediationKind.config_pr
    )


@respx.mock(base_url=API, assert_all_called=False)
async def test_config_pr_opens_branch_file_and_pr_on_feature_branch(respx_mock) -> None:
    gitea = FakeGitea()
    gitea.install(respx_mock)

    result = await GiteaAdapter().correct(_writable_conn(), _req())

    assert result.applied and not result.idempotent_hit
    assert result.pr_number == 77 and result.pr_url.endswith("/pulls/77")
    assert [w[0] for w in gitea.writes] == ["create_branch", "post_file", "create_pr"]
    # The branch was cut from the default branch; the file landed on the FEATURE branch, never
    # the default — no push/force-push to main (Constitution II).
    assert gitea.writes[0][2] == {"new_branch_name": "hangar/license", "old_branch_name": "main"}
    assert gitea.writes[1][2]["branch"] == "hangar/license"
    pr_body = gitea.writes[2][2]
    assert pr_body["head"] == "hangar/license" and pr_body["base"] == "main"
    assert gitea.text("main", "LICENSE") is None
    assert gitea.violations == []


@respx.mock(base_url=API, assert_all_called=False)
async def test_config_pr_is_idempotent_on_existing_open_pr(respx_mock) -> None:
    gitea = FakeGitea()
    gitea.branch_from_base("hangar/license", edits={"LICENSE": "edited by a person"})
    gitea.open_pr("hangar/license", 9)
    gitea.install(respx_mock)

    result = await GiteaAdapter().correct(_writable_conn(), _req())

    assert result.idempotent_hit and result.pr_number == 9
    # No duplicate branch or PR was created, and the person's edit was not touched.
    assert gitea.writes == []
    assert gitea.text("hangar/license", "LICENSE") == "edited by a person"


@respx.mock(base_url=API, assert_all_called=False)
async def test_dependabot_updates_remediation_writes_renovate_config(respx_mock) -> None:
    # Gitea is a Renovate world: the update-bot remediation writes renovate.json, NOT a
    # GitHub-only .github/dependabot.yml — and that path is a detection candidate, so the PR
    # actually clears the finding.
    gitea = FakeGitea()
    gitea.install(respx_mock)

    result = await GiteaAdapter().correct(
        _writable_conn(), _req("dependabot_updates", "Version updates configured")
    )

    assert result.applied
    written = gitea.text("hangar/dependabot_updates", "renovate.json")
    assert written is not None and isinstance(json.loads(written), dict)


async def test_correct_requires_credential() -> None:
    conn = _writable_conn()
    conn.token = None
    with pytest.raises(RuntimeError, match="no decrypted credential"):
        await GiteaAdapter().correct(conn, _req())


def test_gitea_adapter_exposes_no_push_verb() -> None:
    # Corrections are PR-first only — the adapter exposes no push/force-push method.
    names = [n for n in dir(GiteaAdapter()) if not n.startswith("__")]
    assert not any("push" in n.lower() for n in names), names
