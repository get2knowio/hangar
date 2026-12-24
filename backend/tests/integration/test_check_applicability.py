"""Spec 018 — check applicability end to end through the real adapters (respx-mocked APIs).

Facts are derived from reads the interrogation already makes (no new request): the head tree,
the workflow listing, the existing Dockerfile read, ``releases/latest`` and the repository
body's owner type (carried from the stored snapshot on a 304). A fact that cannot be read keeps
the check applicable and ``unknown`` — never a pass, never excluded (Constitution VIII).
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from hangar.domain.models import (
    ApplicabilityOverride,
    Capability,
    Determination,
    ProviderConnection,
    Repo,
    RepoTrait,
    UnknownReason,
)
from hangar.domain.policy import default_policy, determination, evidence_for, score_breakdown
from hangar.providers.base import metered
from hangar.providers.gitea.adapter import GiteaAdapter
from hangar.providers.github.adapter import GitHubAdapter

API = "https://api.github.com"
HEAD = "facade" + "1" * 34
SEVEN = (
    "pinned_deps",
    "lockfile",
    "actions_pinned_sha",
    "dangerous_workflow",
    "release_health",
    "signed_releases",
    "two_fa",
)
FILE_BASED = ("pinned_deps", "lockfile", "actions_pinned_sha", "dangerous_workflow")
ALL_GRANTS = {
    Capability.read_files,
    Capability.read_settings,
    Capability.read_alerts,
    Capability.read_org_policy,
}


def _conn(cid: str = "gh-a", owner: str = "acme", grants=None) -> ProviderConnection:  # noqa: ANN001
    return ProviderConnection(
        id=cid,
        label=f"gh:{owner}",
        provider_type="github",
        scope="org",
        auth_mode="PAT",
        owner=owner,
        granted_capabilities=set(ALL_GRANTS if grants is None else grants),
        has_credential=True,
        token="ghp_x",
    )


def _b64(text: str) -> dict:
    return {
        "type": "file",
        "encoding": "base64",
        "content": base64.b64encode(text.encode()).decode(),
    }


def _blob(path: str) -> dict:
    return {"path": path, "mode": "100644", "type": "blob", "sha": "1" * 40}


def _github(
    mock: respx.MockRouter,
    *,
    owner: str = "acme",
    owner_type: str = "User",
    tree: list[str] | None = None,
    truncated: bool = False,
    files: dict[str, str] | None = None,
    head: httpx.Response | None = None,
    release: httpx.Response | None = None,
    repo_response: httpx.Response | None = None,
    forbidden: tuple[str, ...] = (),
    private: bool | None = False,
) -> None:
    """One GitHub repository ``{owner}/hangar`` as the API serves it (specific routes first).

    ``private`` None leaves both ``private`` and ``visibility`` out of the repository body."""
    base = f"{API}/repos/{owner}/hangar"
    body = {
        "name": "hangar",
        "id": 7,
        "default_branch": "main",
        "description": "d",
        "topics": ["t"],
        "license": {"spdx_id": "MIT"},
        "owner": {"login": owner, "type": owner_type},
    }
    if private is not None:
        body["private"] = private
    mock.get(base).mock(
        return_value=repo_response or httpx.Response(200, headers={"ETag": '"r1"'}, json=body)
    )
    mock.get(f"{base}/commits/main").mock(
        return_value=head
        or httpx.Response(
            200, json={"sha": HEAD, "commit": {"committer": {"date": "2026-12-01T00:00:00Z"}}}
        )
    )
    mock.get(url__regex=rf".*/repos/{owner}/hangar/git/trees/{HEAD}.*").mock(
        return_value=httpx.Response(
            200,
            json={"truncated": truncated, "tree": [_blob(p) for p in (tree or ["README.md"])]},
        )
    )
    for path in forbidden:
        mock.get(f"{base}/contents/{path}").mock(
            return_value=httpx.Response(403, json={"message": "Forbidden"})
        )
    for path, text in (files or {}).items():
        mock.get(f"{base}/contents/{path}").mock(return_value=httpx.Response(200, json=_b64(text)))
    mock.get(f"{base}/releases/latest").mock(
        return_value=release or httpx.Response(404, json={"message": "Not Found"})
    )
    mock.get(url__regex=rf".*/repos/{owner}/hangar/pulls.*").mock(
        return_value=httpx.Response(200, json=[])
    )
    mock.get(url__regex=rf".*/repos/{owner}/hangar/actions/runs.*").mock(
        return_value=httpx.Response(200, json={"workflow_runs": []})
    )
    mock.get(url__regex=rf".*/repos/{owner}/hangar/dependabot/alerts.*").mock(
        return_value=httpx.Response(200, json=[])
    )
    mock.get(f"{API}/orgs/{owner}").mock(
        return_value=httpx.Response(200, json={"two_factor_requirement_enabled": True})
    )


def _fallback(mock: respx.MockRouter) -> None:
    mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))


def _release(days_ago: int = 1) -> httpx.Response:
    when = (datetime.now(UTC) - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")
    return httpx.Response(
        200,
        json={"tag_name": "v1.0.0", "published_at": when, "created_at": when, "assets": []},
    )


def _det(repo: Repo, check_id: str) -> tuple[Determination, UnknownReason | None]:
    return determination(repo, check_id, None)


def _applies(reason: str = "We publish releases from CI") -> ApplicabilityOverride:
    return ApplicabilityOverride(
        decision="applies", reason=reason, by="ops", at=datetime(2026, 12, 1, tzinfo=UTC)
    )


def _contents_paths(mock: respx.MockRouter) -> set[str]:
    return {
        c.request.url.path.split("/contents/", 1)[1]
        for c in mock.calls
        if "/contents/" in c.request.url.path
    }


# ------------------------------------------------------------------------- GitHub (US1)
@respx.mock(base_url=API, assert_all_called=False)
async def test_a_docs_only_user_repo_is_not_scored_on_the_seven_checks(respx_mock) -> None:
    _github(respx_mock, tree=["README.md", "docs/index.md"])
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    assert {t: o.value for t, o in repo.traits.items()} == {
        **dict.fromkeys(RepoTrait, False),
        RepoTrait.public: True,
    }
    for check_id in SEVEN:
        assert _det(repo, check_id) == (Determination.not_applicable, None), check_id
        text = evidence_for(repo, check_id, Determination.not_applicable)
        assert text.startswith("Does not apply"), check_id
    # File-based facts name the revision they were read at.
    for check_id in FILE_BASED:
        assert HEAD[:7] in evidence_for(repo, check_id, Determination.not_applicable)
    b = score_breakdown(repo, default_policy())
    assert b.not_applicable == len(SEVEN) and b.denominator == b.enabled - len(SEVEN)
    assert b.verified_pass + b.fail + b.unknown + b.pending + b.working + b.remediated == (
        b.denominator
    )


@respx.mock(base_url=API, assert_all_called=False)
async def test_adding_an_unpinned_dockerfile_makes_pinned_deps_apply_and_fail(respx_mock) -> None:
    _github(respx_mock, tree=["README.md", "Dockerfile"], files={"Dockerfile": "FROM python:3\n"})
    respx_mock.get(url__regex=r".*/git/blobs/.*").mock(
        return_value=httpx.Response(200, json=_b64("FROM python:3\n"))
    )
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    assert repo.traits[RepoTrait.has_dockerfile].value is True
    assert _det(repo, "pinned_deps") == (Determination.fail, None)
    assert _det(repo, "lockfile")[0] is Determination.not_applicable  # still no manifest


@respx.mock(base_url=API, assert_all_called=False)
async def test_an_org_repo_with_a_release_is_evaluated_as_before(respx_mock) -> None:
    _github(
        respx_mock,
        owner_type="Organization",
        tree=["README.md", "package.json", "package-lock.json", ".github/workflows/ci.yml"],
        files={".github/workflows/ci.yml": "on: [pull_request]\njobs: {}\n"},
        release=_release(),
    )
    respx_mock.get(f"{API}/repos/acme/hangar/contents/.github/workflows").mock(
        return_value=httpx.Response(
            200, json=[{"type": "file", "name": "ci.yml", "path": ".github/workflows/ci.yml"}]
        )
    )
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    values = {t: o.value for t, o in repo.traits.items()}
    assert values == {
        RepoTrait.has_dockerfile: False,
        RepoTrait.has_workflows: True,
        RepoTrait.publishes_releases: True,
        RepoTrait.package_manifest: True,
        RepoTrait.org_owned: True,
        RepoTrait.public: True,
    }
    for check_id in ("two_fa", "signed_releases", "release_health", "lockfile"):
        assert _det(repo, check_id)[0] is not Determination.not_applicable, check_id
    assert _det(repo, "two_fa") == (Determination.verified_pass, None)
    assert _det(repo, "lockfile") == (Determination.verified_pass, None)
    assert _det(repo, "pinned_deps") == (Determination.not_applicable, None)


@respx.mock(base_url=API, assert_all_called=False)
async def test_an_empty_repository_has_no_files(respx_mock) -> None:
    _github(respx_mock, head=httpx.Response(409, json={"message": "Git Repository is empty."}))
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    for trait in (RepoTrait.has_dockerfile, RepoTrait.has_workflows, RepoTrait.package_manifest):
        assert repo.traits[trait].value is False, trait
    for check_id in FILE_BASED:
        assert _det(repo, check_id)[0] is Determination.not_applicable, check_id


@respx.mock(base_url=API, assert_all_called=False)
async def test_same_named_repos_on_two_connections_keep_their_own_facts(respx_mock) -> None:
    _github(respx_mock, owner="acme", owner_type="Organization", tree=["Dockerfile"])
    _github(respx_mock, owner="labs", owner_type="User", tree=["README.md"])
    respx_mock.get(url__regex=r".*/acme/hangar/contents/Dockerfile.*").mock(
        return_value=httpx.Response(200, json=_b64("FROM python:3.12@sha256:" + "a" * 64 + "\n"))
    )
    respx_mock.get(url__regex=r".*/acme/hangar/git/blobs/.*").mock(
        return_value=httpx.Response(200, json=_b64("FROM python:3.12@sha256:" + "a" * 64 + "\n"))
    )
    _fallback(respx_mock)
    adapter = GitHubAdapter()

    a = await adapter.interrogate(_conn("gh-a", "acme"), "hangar")
    b = await adapter.interrogate(_conn("gh-b", "labs"), "hangar")

    assert a is not None and b is not None and a.traits and b.traits
    assert (a.traits[RepoTrait.has_dockerfile].value, b.traits[RepoTrait.has_dockerfile].value) == (
        True,
        False,
    )
    assert (a.traits[RepoTrait.org_owned].value, b.traits[RepoTrait.org_owned].value) == (
        True,
        False,
    )
    assert _det(a, "pinned_deps")[0] is not Determination.not_applicable
    assert _det(b, "pinned_deps")[0] is Determination.not_applicable

    # Persisted per (connection, repo): the sync's upsert keeps them apart.
    from hangar.persistence import repositories as repo_store
    from hangar.persistence.db import apply_migrations, get_sessionmaker
    from hangar.persistence.models import ConnectionRow
    from hangar.services.sync import SyncService

    await apply_migrations()
    sm = get_sessionmaker()
    async with sm() as session:
        now = datetime.now(UTC)
        for cid in ("gh-a", "gh-b"):
            session.add(
                ConnectionRow(
                    id=cid,
                    label=cid,
                    provider_type="github",
                    scope="org",
                    auth_mode="PAT",
                    granted_capabilities=[c.value for c in ALL_GRANTS],
                    created_at=now,
                )
            )
        await session.commit()
        svc = SyncService(sm)
        await svc._upsert_repo(session, a)
        await svc._upsert_repo(session, b)
        await session.commit()
        stored_a = await repo_store.get_repo(session, "hangar", "gh-a")
        stored_b = await repo_store.get_repo(session, "hangar", "gh-b")
    assert stored_a is not None and stored_b is not None
    assert stored_a.traits == a.traits and stored_b.traits == b.traits
    assert stored_a.applicability_overrides == {} == stored_b.applicability_overrides


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_304_carries_org_owned_and_re_derives_the_rest_with_no_new_request(
    respx_mock,
) -> None:
    """Constitution VII's 304-path suite: the repo body and releases/latest revalidate (304);
    org_owned comes from the stored snapshot, the tree facts from this sync's tree, the release
    fact from the remembered releases/latest answer — and the request count is unchanged."""
    adapter = GitHubAdapter()
    conn = _conn()
    body_304 = httpx.Response(304, headers={"ETag": '"r1"'})
    rel_200 = _release()
    rel_200.headers["ETag"] = '"rel1"'
    _github(
        respx_mock,
        owner_type="Organization",
        tree=["README.md", "Dockerfile"],
        files={"Dockerfile": "FROM python:3\n"},
        release=rel_200,
    )
    respx_mock.get(url__regex=r".*/git/blobs/.*").mock(
        return_value=httpx.Response(200, json=_b64("FROM python:3\n"))
    )
    _fallback(respx_mock)
    with metered() as first_meter:
        first = await adapter.interrogate(conn, "hangar")
    assert first is not None and first.traits is not None

    respx_mock.reset()
    respx_mock.routes.clear()
    _github(
        respx_mock,
        owner_type="Organization",
        tree=["README.md", "Dockerfile"],
        files={"Dockerfile": "FROM python:3\n"},
        release=httpx.Response(304, headers={"ETag": '"rel1"'}),
        repo_response=body_304,
    )
    respx_mock.get(url__regex=r".*/git/blobs/.*").mock(
        return_value=httpx.Response(200, json=_b64("FROM python:3\n"))
    )
    _fallback(respx_mock)
    with metered() as second_meter:
        second = await adapter.interrogate(conn, "hangar", previous=first)

    assert second is not None and second.traits is not None
    repo_calls = [c for c in respx_mock.calls if c.request.url.path == "/repos/acme/hangar"]
    assert repo_calls and repo_calls[0].request.headers.get("if-none-match") == '"r1"'
    assert second.traits[RepoTrait.org_owned] == first.traits[RepoTrait.org_owned]
    assert second.traits[RepoTrait.has_dockerfile].value is True
    assert second.traits[RepoTrait.publishes_releases].value is True
    assert second.traits == first.traits
    assert second_meter.count <= first_meter.count  # nothing added for the facts


# ------------------------------------------------------------------ GitHub, unreadable (US2)
@respx.mock(base_url=API, assert_all_called=False)
async def test_without_a_file_grant_file_checks_stay_unknown_and_in_the_denominator(
    respx_mock,
) -> None:
    _github(respx_mock, tree=["README.md"])
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(
        _conn(grants=ALL_GRANTS - {Capability.read_files}), "hangar"
    )

    assert repo is not None and repo.traits is not None
    for trait in (RepoTrait.has_dockerfile, RepoTrait.has_workflows, RepoTrait.package_manifest):
        assert repo.traits[trait].value is None, trait
        assert repo.traits[trait].reason is UnknownReason.missing_permission
    for check_id in ("pinned_deps", "lockfile"):
        det, reason = _det(repo, check_id)
        assert det is Determination.unknown, check_id
        assert reason is UnknownReason.missing_permission, check_id  # the detector's own
    b = score_breakdown(repo, default_policy())
    assert "pinned_deps" not in b.not_applicable_ids and "lockfile" not in b.not_applicable_ids


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_truncated_tree_and_a_refused_dockerfile_read_never_pass(respx_mock) -> None:
    _github(respx_mock, tree=["README.md"], truncated=True, forbidden=("Dockerfile",))
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    fact = repo.traits[RepoTrait.has_dockerfile]
    assert fact.value is None and fact.reason is UnknownReason.missing_permission
    # The detector records that it read nothing (the refused read); its reason stands (FR-009).
    assert repo.unknown_reasons["pinned_deps"] is UnknownReason.missing_permission
    det, reason = _det(repo, "pinned_deps")
    assert (det, reason) == (Determination.unknown, UnknownReason.missing_permission)
    assert "pinned_deps" not in score_breakdown(repo, default_policy()).not_applicable_ids
    # An operator override that says the check applies cannot turn the unread file into a pass.
    forced = repo.model_copy(update={"applicability_overrides": {"pinned_deps": _applies()}})
    assert _det(forced, "pinned_deps") == (Determination.unknown, UnknownReason.missing_permission)


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_refused_latest_release_read_keeps_the_release_checks_unknown(respx_mock) -> None:
    _github(
        respx_mock,
        owner_type="Organization",
        release=httpx.Response(403, json={"message": "Forbidden"}),
    )
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    assert repo.traits[RepoTrait.publishes_releases].value is None
    forced = repo.model_copy(
        update={
            "applicability_overrides": {
                "release_health": _applies(),
                "signed_releases": _applies(),
            }
        }
    )
    for check_id in ("release_health", "signed_releases"):
        # The detector's own reason for the refused read stands (FR-009) — with or without an
        # operator override saying the check applies: never a pass, never a fail.
        assert repo.unknown_reasons[check_id] is UnknownReason.missing_permission, check_id
        for r in (repo, forced):
            assert _det(r, check_id) == (
                Determination.unknown,
                UnknownReason.missing_permission,
            ), check_id
    plain = score_breakdown(repo, default_policy())
    overridden = score_breakdown(forced, default_policy())
    assert (overridden.numerator, overridden.denominator) == (plain.numerator, plain.denominator)


@respx.mock(base_url=API, assert_all_called=False)
async def test_the_head_less_shape_leaves_package_manifest_undetermined_without_a_probe(
    respx_mock,
) -> None:
    _github(respx_mock, head=httpx.Response(403, json={"message": "Forbidden"}))
    respx_mock.get(f"{API}/repos/acme/hangar/contents").mock(
        return_value=httpx.Response(403, json={"message": "Forbidden"})
    )
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    assert repo.traits[RepoTrait.package_manifest].value is None
    probed = _contents_paths(respx_mock)
    assert not {"package.json", "pyproject.toml", "Cargo.toml"} & probed


@respx.mock(base_url=API, assert_all_called=False)
async def test_the_head_less_shape_answers_package_manifest_from_the_root_listing(
    respx_mock,
) -> None:
    _github(respx_mock, head=httpx.Response(403, json={"message": "Forbidden"}))
    respx_mock.get(f"{API}/repos/acme/hangar/contents").mock(
        return_value=httpx.Response(
            200, json=[{"type": "file", "name": "pyproject.toml", "path": "pyproject.toml"}]
        )
    )
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    assert repo.traits[RepoTrait.package_manifest].value is True
    assert not {"package.json", "Cargo.toml"} & _contents_paths(respx_mock)


@pytest.mark.parametrize(
    "shape",
    [
        dict(owner_type="User", tree=["README.md"]),
        dict(
            owner_type="Organization",
            tree=["README.md", "Dockerfile", "package.json"],
            files={"Dockerfile": "FROM python:3\n"},
        ),
    ],
)
@respx.mock(base_url=API, assert_all_called=False)
async def test_withholding_any_grant_never_raises_a_score(respx_mock, shape: dict) -> None:
    """SC-003: losing access can only lower a figure or leave it unmeasured."""
    _github(respx_mock, release=_release(), **shape)
    respx_mock.get(url__regex=r".*/git/blobs/.*").mock(
        return_value=httpx.Response(200, json=_b64("FROM python:3\n"))
    )
    _fallback(respx_mock)
    adapter = GitHubAdapter()
    full = await adapter.interrogate(_conn(), "hangar")
    assert full is not None
    with_all = score_breakdown(full, default_policy()).score_pct
    assert with_all is not None
    for grant in ALL_GRANTS:
        partial = await GitHubAdapter().interrogate(_conn(grants=ALL_GRANTS - {grant}), "hangar")
        assert partial is not None
        pct = score_breakdown(partial, default_policy()).score_pct
        assert pct is None or pct <= with_all, (grant, pct, with_all)


# --------------------------------------------------------------------------- Gitea (US1/US2)
GITEA_WEB = "https://gitea.example.com"
GITEA_API = f"{GITEA_WEB}/api/v1"


def _gitea_conn() -> ProviderConnection:
    return ProviderConnection(
        id="gitea-a",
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


def _gitea(  # noqa: ANN202
    mock: respx.MockRouter,
    *,
    tree: list[str],
    release: httpx.Response | None = None,
    body: dict | None = None,
):
    """``body`` adds fields to the repository body (e.g. ``private``)."""
    base = f"{GITEA_API}/repos/acme/hangar"
    mock.get(base).mock(
        return_value=httpx.Response(
            200,
            json={
                "name": "hangar",
                "default_branch": "main",
                "description": "d",
                "id": 9,
                "owner": {"login": "acme"},
                **(body or {}),
            },
        )
    )
    mock.get(f"{base}/branches/main").mock(
        return_value=httpx.Response(
            200, json={"name": "main", "commit": {"id": HEAD, "timestamp": "2026-12-01T00:00:00Z"}}
        )
    )
    mock.get(url__regex=rf".*/git/trees/{HEAD}.*").mock(
        return_value=httpx.Response(
            200,
            json={"tree": [_blob(p) for p in tree], "truncated": False, "total_count": len(tree)},
        )
    )
    mock.get(f"{base}/releases/latest").mock(
        return_value=release or httpx.Response(404, json={"message": "Not Found"})
    )
    mock.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}))


@respx.mock(assert_all_called=False)
async def test_gitea_docs_only_repo_and_an_undetermined_owner(respx_mock) -> None:
    _gitea(respx_mock, tree=["README.md"])

    repo = await GiteaAdapter().interrogate(_gitea_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    org = repo.traits[RepoTrait.org_owned]
    assert org.value is None and org.reason is UnknownReason.unavailable
    for check_id in FILE_BASED + ("release_health", "signed_releases"):
        assert _det(repo, check_id) == (Determination.not_applicable, None), check_id
    # Whether two_fa applies is undetermined: it stays unknown with the detector's own reason.
    assert _det(repo, "two_fa") == (Determination.unknown, UnknownReason.unavailable)
    assert "two_fa" not in score_breakdown(repo, default_policy()).not_applicable_ids


@respx.mock(assert_all_called=False)
async def test_gitea_dockerfile_and_release_make_their_checks_apply(respx_mock) -> None:
    _gitea(respx_mock, tree=["README.md", "Dockerfile", "Cargo.toml"], release=_release())
    respx_mock.get(f"{GITEA_API}/repos/acme/hangar/contents/Dockerfile").mock(
        return_value=httpx.Response(200, json=_b64("FROM rust:1\n"))
    )

    repo = await GiteaAdapter().interrogate(_gitea_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    assert repo.traits[RepoTrait.has_dockerfile].value is True
    assert repo.traits[RepoTrait.package_manifest].value is True
    assert repo.traits[RepoTrait.publishes_releases].value is True
    for check_id in ("pinned_deps", "lockfile", "release_health", "signed_releases"):
        assert _det(repo, check_id)[0] is not Determination.not_applicable, check_id


# ------------------------------------------------- review: applies overrides + unread evidence
@respx.mock(base_url=API, assert_all_called=False)
async def test_an_applies_override_on_a_repo_without_a_dockerfile_is_no_pass(respx_mock) -> None:
    _github(respx_mock, tree=["README.md"])
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    assert repo.traits[RepoTrait.has_dockerfile].value is False
    forced = repo.model_copy(update={"applicability_overrides": {"pinned_deps": _applies()}})
    assert _det(forced, "pinned_deps") == (
        Determination.unknown,
        UnknownReason.override_without_subject,
    )
    text = evidence_for(
        forced, "pinned_deps", Determination.unknown, UnknownReason.override_without_subject
    )
    assert "No Dockerfile" in text and "operator override" in text
    assert score_breakdown(forced, default_policy()).numerator == (
        score_breakdown(repo, default_policy()).numerator
    )


@respx.mock(base_url=API, assert_all_called=False)
async def test_an_unlisted_workflow_directory_gives_no_workflow_pass_or_fail(respx_mock) -> None:
    # Truncated tree that does not settle .github/workflows, and the listing is refused.
    _github(respx_mock, tree=["README.md"], truncated=True)
    respx_mock.get(f"{API}/repos/acme/hangar/contents/.github/workflows").mock(
        return_value=httpx.Response(403, json={"message": "Forbidden"})
    )
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    assert repo.traits[RepoTrait.has_workflows].value is None
    workflow_checks = (
        "dep_review",
        "conventional",
        "actions_pinned_sha",
        "dangerous_workflow",
        "ci_tests_on_pr",
        "sbom",
        "signed_releases",
    )
    for check_id in workflow_checks:
        assert check_id not in repo.fails, check_id
        assert repo.unknown_reasons.get(check_id) is UnknownReason.undeterminable, check_id
    forced = repo.model_copy(
        update={
            "applicability_overrides": {
                "actions_pinned_sha": _applies(),
                "dangerous_workflow": _applies(),
            }
        }
    )
    for check_id in ("actions_pinned_sha", "dangerous_workflow"):
        assert _det(forced, check_id) == (Determination.unknown, UnknownReason.undeterminable)


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_release_without_a_readable_head_date_is_no_release_health_pass(
    respx_mock,
) -> None:
    _github(
        respx_mock,
        head=httpx.Response(403, json={"message": "Forbidden"}),
        release=_release(days_ago=40),
    )
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None
    assert "release_health" not in repo.fails
    assert repo.unknown_reasons.get("release_health") is UnknownReason.undeterminable
    assert _det(repo, "release_health") == (Determination.unknown, UnknownReason.undeterminable)


@respx.mock(assert_all_called=False)
async def test_gitea_refused_reads_and_an_applies_override_never_pass(respx_mock) -> None:
    _gitea(
        respx_mock, tree=["README.md"], release=httpx.Response(403, json={"message": "Forbidden"})
    )

    repo = await GiteaAdapter().interrogate(_gitea_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    assert repo.traits[RepoTrait.publishes_releases].value is None
    assert repo.unknown_reasons.get("release_health") is UnknownReason.missing_permission
    forced = repo.model_copy(
        update={
            "applicability_overrides": {
                "release_health": _applies(),
                "pinned_deps": _applies("Dockerfile under docker/"),
            }
        }
    )
    assert _det(forced, "release_health") == (
        Determination.unknown,
        UnknownReason.missing_permission,
    )
    # No Dockerfile in the (complete) tree: the override has no subject to verify.
    assert _det(forced, "pinned_deps") == (
        Determination.unknown,
        UnknownReason.override_without_subject,
    )


# ------------------------------------- #274: Go, Ruby, PHP and Pipenv manifests and lockfiles
ECOSYSTEMS = [
    ("go.mod", "go.sum"),
    ("Gemfile", "Gemfile.lock"),
    ("composer.json", "composer.lock"),
    ("Pipfile", "Pipfile.lock"),
]
_NEW_PATHS = {p for pair in ECOSYSTEMS for p in pair}


@pytest.mark.parametrize(("manifest", "lock"), ECOSYSTEMS)
@pytest.mark.parametrize("locked", [False, True])
@respx.mock(base_url=API, assert_all_called=False)
async def test_github_reads_each_newer_ecosystem_from_the_tree(
    respx_mock, manifest: str, lock: str, locked: bool
) -> None:
    """A repository whose only manifest is go.mod / Gemfile / composer.json / Pipfile has a
    package manifest, so ``lockfile`` applies: it fails without the lockfile and passes with
    it — answered from the one tree, with no probe for any of these paths."""
    _github(respx_mock, tree=["README.md", manifest] + ([lock] if locked else []))
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    fact = repo.traits[RepoTrait.package_manifest]
    assert fact.value is True and manifest in fact.evidence
    expected = Determination.verified_pass if locked else Determination.fail
    assert _det(repo, "lockfile") == (expected, None)
    assert not _NEW_PATHS & _contents_paths(respx_mock)


@pytest.mark.parametrize(("manifest", "lock"), ECOSYSTEMS)
@pytest.mark.parametrize("locked", [False, True])
@respx.mock(assert_all_called=False)
async def test_gitea_reads_each_newer_ecosystem_from_the_tree(
    respx_mock, manifest: str, lock: str, locked: bool
) -> None:
    _gitea(respx_mock, tree=["README.md", manifest] + ([lock] if locked else []))

    repo = await GiteaAdapter().interrogate(_gitea_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    fact = repo.traits[RepoTrait.package_manifest]
    assert fact.value is True and manifest in fact.evidence
    expected = Determination.verified_pass if locked else Determination.fail
    assert _det(repo, "lockfile") == (expected, None)
    assert not _NEW_PATHS & _contents_paths(respx_mock)


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_truncated_tree_leaves_the_newer_manifests_undetermined(respx_mock) -> None:
    """A truncated tree that does not list go.mod & co. never reads as "no manifest": the fact
    is undetermined and names the paths it could not settle (Constitution VIII)."""
    _github(respx_mock, tree=["README.md"], truncated=True)
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    fact = repo.traits[RepoTrait.package_manifest]
    assert fact.value is None and fact.reason is UnknownReason.undeterminable
    for manifest, _lock in ECOSYSTEMS:
        assert manifest in fact.evidence, manifest
    assert _det(repo, "lockfile")[0] is not Determination.not_applicable


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_complete_tree_without_any_manifest_names_every_ecosystem(respx_mock) -> None:
    _github(respx_mock, tree=["README.md"])
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    fact = repo.traits[RepoTrait.package_manifest]
    assert fact.value is False
    for manifest, _lock in ECOSYSTEMS:
        assert manifest in fact.evidence, manifest
    assert _det(repo, "lockfile") == (Determination.not_applicable, None)


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_stray_go_sum_without_go_mod_locks_nothing(respx_mock) -> None:
    _github(respx_mock, tree=["README.md", "package.json", "go.sum"])
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None
    assert _det(repo, "lockfile") == (Determination.fail, None)


@respx.mock(base_url=API, assert_all_called=False)
async def test_without_a_tree_the_newer_lockfiles_add_no_probe(respx_mock) -> None:
    """No tree (head refused); the root listing names only package.json. The four lockfiles
    #274 added are not probed — their manifests are settled absent — so the fallback makes
    exactly the requests it made before (docs/sync-cost.md)."""
    _github(respx_mock, head=httpx.Response(403, json={"message": "Forbidden"}))
    respx_mock.get(f"{API}/repos/acme/hangar/contents").mock(
        return_value=httpx.Response(
            200, json=[{"type": "file", "name": "package.json", "path": "package.json"}]
        )
    )
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    assert repo.traits[RepoTrait.package_manifest].value is True
    assert not _NEW_PATHS & _contents_paths(respx_mock)
    assert _det(repo, "lockfile") == (Determination.fail, None)


@respx.mock(base_url=API, assert_all_called=False)
async def test_without_a_tree_a_go_module_has_its_go_sum_probed(respx_mock) -> None:
    _github(respx_mock, head=httpx.Response(403, json={"message": "Forbidden"}))
    respx_mock.get(f"{API}/repos/acme/hangar/contents").mock(
        return_value=httpx.Response(
            200, json=[{"type": "file", "name": "go.mod", "path": "go.mod"}]
        )
    )
    respx_mock.get(f"{API}/repos/acme/hangar/contents/go.sum").mock(
        return_value=httpx.Response(200, json=_b64("h1:x\n"))
    )
    _fallback(respx_mock)

    repo = await GitHubAdapter().interrogate(_conn(), "hangar")

    assert repo is not None and repo.traits is not None
    assert repo.traits[RepoTrait.package_manifest].value is True
    assert _det(repo, "lockfile") == (Determination.verified_pass, None)


@respx.mock(assert_all_called=False)
async def test_gitea_a_stray_go_sum_without_go_mod_locks_nothing(respx_mock) -> None:
    _gitea(respx_mock, tree=["README.md", "package.json", "go.sum"])

    repo = await GiteaAdapter().interrogate(_gitea_conn(), "hangar")

    assert repo is not None
    assert _det(repo, "lockfile") == (Determination.fail, None)
