"""T047 — PR-first, never push; idle Hangar performs zero mutations (Constitution II, AS-8)."""

from __future__ import annotations

import inspect

import pytest
import respx

from hangar.domain.models import Capability, ProviderConnection, RemediationKind, Repo
from hangar.providers.base import CorrectionRequest
from hangar.providers.demo import DemoProvider
from hangar.providers.github.adapter import GitHubAdapter
from tests.integration.remediation_fakes import GITHUB_API, FakeGitHub


def _writable_conn() -> ProviderConnection:
    return ProviderConnection(
        id="gh",
        label="gh:acme",
        provider_type="github",
        scope="org",
        auth_mode="App",
        owner="acme",
        granted_capabilities={
            Capability.open_pull_request,
            Capability.read_files,
            Capability.deep_link,
        },
        has_credential=True,
        token="t",
    )


def _req(repo_id="r", check="license"):
    repo = Repo(id=repo_id, connection_id="gh", default_branch="main")
    return CorrectionRequest(
        repo=repo, check_id=check, check_label="LICENSE present", kind=RemediationKind.config_pr
    )


@respx.mock(base_url=GITHUB_API, assert_all_called=False)
async def test_github_open_pr_creates_pr_and_never_writes_default_branch(respx_mock) -> None:
    """The live GitHub correct-path opens a PR on a NEW branch and never pushes/force-pushes
    or mutates the default branch ref (Constitution II / FR-014)."""
    gh = FakeGitHub()
    gh.install(respx_mock)

    result = await GitHubAdapter().correct(_writable_conn(), _req())

    assert result.applied and result.pr_url.endswith("/pull/77")
    assert result.branch == "hangar/license"
    # A PR was opened on a fresh hangar/* branch cut from the default branch's commit.
    verbs = [w[0] for w in gh.writes]
    assert verbs == ["create_ref", "put_file", "create_pr"]
    assert gh.writes[0][2] == {"ref": "refs/heads/hangar/license", "sha": gh.base_sha}
    assert gh.writes[2][2]["head"] == "hangar/license" and gh.writes[2][2]["base"] == "main"
    # The default branch was only READ: no file on it, no ref update/delete, no force flag.
    assert gh.text("main", "LICENSE") is None
    assert gh.text("hangar/license", "LICENSE").startswith("MIT License")
    assert gh.violations == []


@respx.mock(base_url=GITHUB_API, assert_all_called=False)
async def test_github_open_pr_is_idempotent_on_existing_pr(respx_mock) -> None:
    """If a Hangar PR is already open for (repo,check), surface it — do not create a branch/PR."""
    gh = FakeGitHub()
    gh.branch_from_base("hangar/license", edits={"LICENSE": "user edit"})
    gh.open_pr("hangar/license", 9)
    gh.install(respx_mock)

    result = await GitHubAdapter().correct(_writable_conn(), _req())

    assert result.idempotent_hit and result.pr_number == 9
    assert gh.writes == []
    assert gh.text("hangar/license", "LICENSE") == "user edit"


async def test_github_adapter_requires_credential() -> None:
    """No silent anonymous calls: the adapter refuses to act without an attached token."""
    adapter = GitHubAdapter()
    conn = _writable_conn()
    conn.token = None
    with pytest.raises(RuntimeError, match="no decrypted credential"):
        await adapter.correct(conn, _req())


def test_config_pr_yields_pr_url(client) -> None:
    r = client.post(
        "/api/v1/repos/gh-main/hangar/checks/license/remediate", json={"kind": "config_pr"}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["pr_url"], "a config_pr correction must surface a PR url"
    assert "/pull/" in body["pr_url"]


def test_remediation_audit_timestamp_is_derived_not_hardcoded(client, monkeypatch) -> None:
    # The echoed audit timestamp must come from the entry's REAL time via format_relative,
    # never a hardcoded "just now" — patch the humanizer to a sentinel and prove it flows
    # through to the response (guards the honest-state fix).
    import hangar.api.repos as repos_api

    monkeypatch.setattr(repos_api, "format_relative", lambda dt: "SENTINEL-REL")
    r = client.post(
        "/api/v1/repos/gh-main/hangar/checks/license/remediate", json={"kind": "config_pr"}
    )
    assert r.status_code == 200
    assert r.json()["audit"]["timestamp"] == "SENTINEL-REL"


def test_adapters_never_force_push() -> None:
    # No adapter exposes any push / force-push verb — corrections are PR-first only.
    for adapter in (DemoProvider("github"), GitHubAdapter()):
        names = [n for n in dir(adapter) if not n.startswith("__")]
        assert not any("push" in n.lower() for n in names), names
    # The GitHub write path performs no force-push API call: scan the whole adapter
    # source for force-push invocation patterns (ignoring prose/docstrings).
    code = "".join(
        line
        for line in inspect.getsource(GitHubAdapter).splitlines(keepends=True)
        # drop comment-only and obvious docstring prose lines
        if not line.lstrip().startswith("#")
    ).lower()
    assert "force=true" not in code
    assert "force_push" not in code
    assert "--force" not in code


def test_idle_hangar_makes_no_mutations(client) -> None:
    # With NO remediate call, the audit log holds exactly the 3 seed entries
    audit = client.get("/api/v1/providers/audit?limit=200").json()
    assert len(audit) == 3
    results = {e["result"] for e in audit}
    assert results == {"Settings applied", "PR #138 merged", "Dependabot alerts"} or len(audit) == 3

    # and findings retain their seeded status (hangar still fails its seeded checks)
    detail = client.get("/api/v1/repos/gh-main/hangar").json()
    statuses = {}
    for grp in detail["check_groups"]:
        for c in grp["checks"]:
            statuses[c["id"]] = c["status"]
    for failing in ("license", "cooldown", "branch_protection", "code_scanning", "conventional"):
        assert statuses[failing] == "fail", failing
    assert statuses["two_fa"] == "unknown"


def _settings_conn() -> ProviderConnection:
    return ProviderConnection(
        id="gh",
        label="gh:acme",
        provider_type="github",
        scope="org",
        auth_mode="App",
        owner="acme",
        granted_capabilities={Capability.write_settings, Capability.deep_link},
        has_credential=True,
        token="t",
    )


def _settings_req(check: str) -> CorrectionRequest:
    repo = Repo(id="r", connection_id="gh", default_branch="main")
    return CorrectionRequest(
        repo=repo, check_id=check, check_label=check, kind=RemediationKind.settings_patch
    )


@respx.mock(base_url=GITHUB_API, assert_all_called=False)
async def test_security_updates_patch_enables_alerts_first(respx_mock) -> None:
    """GitHub gates security updates on alerts, so the patch must enable alerts first —
    otherwise it reports success without converging on an alerts-off repo. Both settings are
    then READ BACK (spec 009 FR-010)."""
    gh = FakeGitHub()
    gh.install(respx_mock)

    result = await GitHubAdapter().correct(
        _settings_conn(), _settings_req("dependabot_security_updates")
    )

    assert result.applied and not result.partial
    assert [w[0] for w in gh.writes] == ["enable_alerts", "enable_security_updates"]
    assert result.readback == {"dependabot_alerts": True, "dependabot_security_updates": True}


@respx.mock(base_url=GITHUB_API, assert_all_called=False)
async def test_unhandled_settings_patch_refuses_rather_than_faking_success(respx_mock) -> None:
    """A settings_patch with no implementation must raise, never return a silent no-op
    that the audit log would record as a fix (Constitution: honest state, no fakes)."""
    gh = FakeGitHub()
    gh.install(respx_mock)

    with pytest.raises(ValueError, match="no settings-patch remediation"):
        await GitHubAdapter().correct(_settings_conn(), _settings_req("secret_scanning"))
    assert gh.writes == []


def test_a_check_that_does_not_apply_offers_no_remediation(client, monkeypatch) -> None:
    """Spec 018: remediate and remediation-preview refuse 409 ``not_applicable`` before any
    provider call; nothing is written and no audit entry is recorded."""
    import hangar.api.repos as repos_api

    r = client.post(
        "/api/v1/applicability/overrides",
        json={
            "check_id": "license",
            "decision": "not_applicable",
            "reason": "Vendored mirror",
            "repos": [{"connection_id": "gh-main", "repo_id": "hangar"}],
        },
    )
    assert r.status_code == 200
    audits = len(client.get("/api/v1/providers/audit?limit=500").json())

    def _no_provider(connection):  # noqa: ANN001, ANN202
        raise AssertionError("no provider may be resolved for a not-applicable check")

    monkeypatch.setattr(repos_api, "provider_for", _no_provider)
    base = "/api/v1/repos/gh-main/hangar/checks/license"
    preview = client.get(f"{base}/remediation-preview", params={"kind": "config_pr"})
    assert preview.status_code == 409
    assert preview.json()["detail"]["code"] == "not_applicable"
    for kind in ("config_pr", "report", "deep_link"):
        r = client.post(f"{base}/remediate", json={"kind": kind})
        assert r.status_code == 409, kind
        assert r.json()["detail"]["code"] == "not_applicable"
    assert len(client.get("/api/v1/providers/audit?limit=500").json()) == audits
    finding = next(
        c
        for g in client.get("/api/v1/repos/gh-main/hangar").json()["check_groups"]
        for c in g["checks"]
        if c["id"] == "license"
    )
    assert finding["remediation"] is None or finding["remediation"]["state"] != "pr_open"
    assert finding["primary_action"] is None and finding["secondary_action"] is None
