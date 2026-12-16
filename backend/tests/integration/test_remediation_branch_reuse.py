"""Spec 009 D7: idempotent retries reuse the PR or its branch and keep a person's edits.

Driven through the real GitHub and Gitea adapters and their real HTTP clients against the
stateful fakes in ``remediation_fakes``. Each case also asserts the PR-first invariants: no
write to the default branch, no ref update, delete or force flag.
"""

from __future__ import annotations

import pytest
import respx
import yaml

from hangar.domain.models import (
    Capability,
    ProviderConnection,
    PrState,
    RemediationKind,
    Repo,
)
from hangar.providers.base import ContentUnsafe, CorrectionRequest
from hangar.providers.gitea.adapter import GiteaAdapter
from hangar.providers.github.adapter import GitHubAdapter
from tests.integration.remediation_fakes import (
    GITEA_API,
    GITEA_WEB,
    GITHUB_API,
    FakeGitea,
    FakeGitHub,
)

_CAPS = {
    Capability.open_pull_request,
    Capability.write_settings,
    Capability.read_files,
    Capability.deep_link,
}


def _github_conn() -> ProviderConnection:
    return ProviderConnection(
        id="gh", label="gh:acme", provider_type="github", scope="org", auth_mode="pat",
        owner="acme", granted_capabilities=_CAPS, has_credential=True, token="t",
    )  # fmt: skip


def _gitea_conn() -> ProviderConnection:
    return ProviderConnection(
        id="gitea", label="gitea:acme", provider_type="gitea", scope="org",
        auth_mode="Scoped token", base_url=GITEA_WEB, owner="acme",
        granted_capabilities=_CAPS, has_credential=True, token="pat",
    )  # fmt: skip


def _req(repo: str, check: str, kind=RemediationKind.config_pr, target=None) -> CorrectionRequest:
    return CorrectionRequest(
        repo=Repo(id=repo, connection_id="x", default_branch="main"),
        check_id=check,
        check_label=check,
        kind=kind,
        target=target,
    )


PROVIDERS = [
    pytest.param(
        (FakeGitHub, "r", GITHUB_API, GitHubAdapter, _github_conn, "create_ref"), id="github"
    ),
    pytest.param(
        (FakeGitea, "hangar", GITEA_API, GiteaAdapter, _gitea_conn, "create_branch"), id="gitea"
    ),
]


@pytest.fixture(params=PROVIDERS)
def world(request):
    fake_cls, repo, api, adapter_cls, conn, create_verb = request.param
    with respx.mock(base_url=api, assert_all_called=False) as mock:
        fake = fake_cls(name=repo)
        fake.install(mock)
        yield fake, repo, adapter_cls(), conn(), create_verb


def _verbs(fake) -> list[str]:
    return [w[0] for w in fake.writes]


async def test_reuses_a_branch_with_a_persons_edits_and_never_overwrites_them(world) -> None:
    """The PR was closed unmerged, but its branch still carries the person's edit: a retry
    opens a new PR from that branch without touching the file."""
    fake, repo, adapter, conn, create_verb = world
    fake.branch_from_base("hangar/security_md", edits={"SECURITY.md": "# Edited by a person\n"})
    fake.open_pr("hangar/security_md", 5, state="closed")

    result = await adapter.correct(conn, _req(repo, "security_md"))

    assert result.branch == "hangar/security_md" and result.reused_branch is True
    assert _verbs(fake) == ["create_pr"]
    assert fake.text("hangar/security_md", "SECURITY.md") == "# Edited by a person\n"
    assert fake.violations == []


async def test_a_branch_left_without_the_file_gets_it_written(world) -> None:
    """A retry after a write that never landed: the branch exists (with other work), the file
    is missing, so it is written there — and the branch is not recreated."""
    fake, repo, adapter, conn, create_verb = world
    fake.branch_from_base("hangar/security_md", edits={"notes.txt": "wip\n"})

    result = await adapter.correct(conn, _req(repo, "security_md"))

    assert result.branch == "hangar/security_md" and result.reused_branch is False
    assert create_verb not in _verbs(fake)
    assert fake.text("hangar/security_md", "SECURITY.md").startswith("# Security policy")
    assert fake.violations == []


async def test_a_spent_branch_is_replaced_by_one_named_after_the_base(world) -> None:
    """The earlier PR merged, then the check drifted: the canonical branch has nothing the
    base lacks. A new branch named after the base revision is cut; the old ref is untouched."""
    fake, repo, adapter, conn, create_verb = world
    fake.branch_from_base("hangar/security_md")
    spent_sha = fake.branches["hangar/security_md"]

    result = await adapter.correct(conn, _req(repo, "security_md"))

    expected = f"hangar/security_md-{fake.base_sha[:7]}"
    assert result.branch == expected
    assert _verbs(fake)[0] == create_verb
    assert fake.branches["hangar/security_md"] == spent_sha
    assert fake.text(expected, "SECURITY.md").startswith("# Security policy")
    assert fake.violations == []
    # A second click converges on the PR just opened (idempotent), writing nothing.
    writes = len(fake.writes)
    again = await adapter.correct(conn, _req(repo, "security_md"))
    assert again.idempotent_hit and again.pr_number == result.pr_number
    assert len(fake.writes) == writes


async def test_a_squash_merged_branch_is_spent_even_though_it_looks_ahead(world) -> None:
    """Regression: a squash or rebase merge lands new commits on the base, so the old branch
    still counts as "ahead". Its merged PR marks it spent; the stale branch is not reused."""
    fake, repo, adapter, conn, create_verb = world
    fake.branch_from_base("hangar/security_md", edits={"SECURITY.md": "# Old fix\n"})
    fake.open_pr("hangar/security_md", 5, state="closed", merged=True)

    result = await adapter.correct(conn, _req(repo, "security_md"))

    assert result.branch == f"hangar/security_md-{fake.base_sha[:7]}"
    assert _verbs(fake)[0] == create_verb
    assert fake.text("hangar/security_md", "SECURITY.md") == "# Old fix\n"
    assert fake.violations == []


async def test_the_pr_carries_exactly_the_previewed_content(world) -> None:
    fake, repo, adapter, conn, _ = world
    plan = await adapter.plan_correction(conn, _req(repo, "contributing"))
    assert plan.diff and plan.diff.startswith("--- /dev/null")
    assert plan.base_revision == fake.base_sha and plan.branch == "hangar/contributing"
    assert fake.writes == []  # a preview writes nothing

    req = _req(repo, "contributing")
    req.plan = plan
    await adapter.correct(conn, req)
    assert fake.text("hangar/contributing", plan.path) == plan.content


async def test_an_existing_file_is_refused_not_replaced(world) -> None:
    fake, repo, adapter, conn, _ = world
    fake.commit("main", {"SECURITY.md": "# Ours\n"})
    with pytest.raises(ContentUnsafe):
        await adapter.correct(conn, _req(repo, "security_md"))
    assert fake.writes == [] and fake.text("main", "SECURITY.md") == "# Ours\n"


_DEPENDABOT = """\
version: 2
updates:
  - package-ecosystem: npm  # app
    directory: /
    schedule:
      interval: daily
"""


async def test_cooldown_edits_the_existing_config_in_place(world) -> None:
    fake, repo, adapter, conn, _ = world
    fake.commit("main", {".github/dependabot.yml": _DEPENDABOT})

    plan = await adapter.plan_correction(conn, _req(repo, "cooldown", target=10))
    assert plan.path == ".github/dependabot.yml" and plan.existing is True
    result = await adapter.correct(conn, _req(repo, "cooldown", target=10))

    written = fake.text(result.branch, ".github/dependabot.yml")
    assert written == plan.content
    assert written.startswith(_DEPENDABOT)  # every original line kept
    assert yaml.safe_load(written)["updates"][0]["cooldown"] == {"default-days": 10}
    assert fake.text("main", ".github/dependabot.yml") == _DEPENDABOT
    assert fake.violations == []


async def test_a_reused_branch_with_an_edited_config_keeps_the_edit(world) -> None:
    fake, repo, adapter, conn, _ = world
    fake.commit("main", {".github/dependabot.yml": _DEPENDABOT})
    mine = _DEPENDABOT + "    cooldown:\n      default-days: 2\n"
    fake.branch_from_base("hangar/cooldown", edits={".github/dependabot.yml": mine})

    result = await adapter.correct(conn, _req(repo, "cooldown"))

    assert result.reused_branch is True
    assert fake.text("hangar/cooldown", ".github/dependabot.yml") == mine
    assert _verbs(fake) == ["create_pr"]


async def test_pull_request_status_reads_merge_evidence(world) -> None:
    fake, repo, adapter, conn, _ = world
    fake.open_pr("hangar/x", 12, state="closed", merged=True)
    fake.open_pr("hangar/y", 13, state="closed")
    fake.open_pr("hangar/z", 14)
    r = Repo(id=repo, connection_id="x", default_branch="main")
    merged = await adapter.pull_request_status(conn, r, 12)
    assert merged.state is PrState.merged and merged.merge_commit_sha and merged.merged_at
    assert (await adapter.pull_request_status(conn, r, 13)).state is PrState.closed
    assert (await adapter.pull_request_status(conn, r, 14)).state is PrState.open
    with pytest.raises(LookupError):
        await adapter.pull_request_status(conn, r, 99)


# ------------------------------------------------------------------------ GitHub settings
@respx.mock(base_url=GITHUB_API, assert_all_called=False)
async def test_security_updates_partial_completion_is_read_back(respx_mock) -> None:
    gh = FakeGitHub()
    gh.fail_enable_security_updates = True
    gh.install(respx_mock)

    result = await GitHubAdapter().correct(
        _github_conn(), _req("r", "dependabot_security_updates", RemediationKind.settings_patch)
    )

    assert result.partial is True
    assert result.readback == {
        "dependabot_alerts": True,
        "dependabot_security_updates": False,
    }
    assert "security updates failed (422)" in result.summary


@respx.mock(base_url=GITHUB_API, assert_all_called=False)
async def test_settings_preview_reads_the_current_values_and_writes_nothing(respx_mock) -> None:
    gh = FakeGitHub()
    gh.alerts_on = True
    gh.install(respx_mock)

    plan = await GitHubAdapter().plan_correction(
        _github_conn(), _req("r", "dependabot_security_updates", RemediationKind.settings_patch)
    )

    assert [(s.name, s.current, s.proposed) for s in plan.settings] == [
        ("dependabot_alerts", True, True),
        ("dependabot_security_updates", False, True),
    ]
    assert gh.writes == []


@respx.mock(base_url=GITEA_API, assert_all_called=False)
async def test_gitea_refuses_when_the_base_moved_since_the_preview(respx_mock) -> None:
    """Gitea cuts a branch from the base's current head: if the file changed since the
    preview, the previewed edit is not written over the newer file."""
    gitea = FakeGitea()
    gitea.commit("main", {".github/dependabot.yml": _DEPENDABOT})
    gitea.install(respx_mock)
    adapter = GiteaAdapter()
    plan = await adapter.plan_correction(_gitea_conn(), _req("hangar", "cooldown"))
    gitea.commit("main", {".github/dependabot.yml": _DEPENDABOT + "# changed\n"})

    req = _req("hangar", "cooldown")
    req.plan = plan
    with pytest.raises(ContentUnsafe, match="since the preview"):
        await adapter.correct(_gitea_conn(), req)
    assert not any(v.startswith("put") for v, *_ in gitea.writes)
    assert gitea.violations == []
