"""What each GitHub signal needs from a credential — the single source (spec 013 FR-002/FR-005).

Hangar's read checks are decided from a handful of GitHub REST reads ("signals"). This table
names, per signal, the GitHub App permission, the fine-grained PAT permission, the classic
PAT scope and the equivalent Gitea token scope it needs, and which catalog checks it feeds.

It is provider data, so it lives in the provider seam (Constitution I). Three things are
derived from it and tested against it, so they cannot drift:

- the App manifest's ``default_permissions`` (:func:`manifest_permissions`): a read-only
  connection asks for exactly the read set below and nothing else; a writable one adds exactly
  :data:`WRITE_GRANTS` (least privilege, Constitution III);
- the "permissions by signal" table in ``docs/connecting.md`` (a test parses it);
- coverage: every catalog check appears in at least one row.

``confirmed=False`` marks a row whose permission name has not yet been observed on a real
account (it is what the manifest grants today); the owner's qualification run confirms it.
"""

from __future__ import annotations

from dataclasses import dataclass

from hangar.domain.models import Capability


@dataclass(frozen=True, slots=True)
class SignalGrant:
    signal: str
    reads: str
    app: str  # GitHub App permission, "<name>: read"
    fine_grained: str
    classic: str
    gitea: str
    checks: tuple[str, ...]
    confirmed: bool = True


SIGNALS: tuple[SignalGrant, ...] = (
    SignalGrant(
        signal="Repository metadata",
        reads="GET /repos/{o}/{r}",
        app="metadata: read",
        fine_grained="Metadata: read",
        classic="repo (public_repo for public repos only)",
        gitea="read:repository",
        checks=("license", "description", "default_branch"),
    ),
    SignalGrant(
        signal="Private vulnerability reporting",
        reads="GET …/private-vulnerability-reporting (public repositories only)",
        app="metadata: read",
        fine_grained="Metadata: read",
        classic="repo (public_repo for public repos only)",
        gitea="not available on Gitea",
        checks=("private_vulnerability_reporting",),
    ),
    SignalGrant(
        signal="Security & analysis settings",
        reads="GET /repos/{o}/{r} → security_and_analysis (admin-only field)",
        app="administration: read",
        fine_grained="Administration: read",
        classic="repo (as a repository admin)",
        gitea="not available on Gitea",
        checks=("secret_scanning",),
        confirmed=False,
    ),
    SignalGrant(
        signal="Files, workflows, tree and releases",
        reads="GET …/commits/{branch}, …/git/trees, …/git/blobs, …/contents, …/releases/latest",
        app="contents: read",
        fine_grained="Contents: read",
        classic="repo (public_repo for public repos only)",
        gitea="read:repository",
        checks=(
            "readme",
            "readme_badges",
            "security_md",
            "contributing",
            "codeowners",
            "changelog",
            "lockfile",
            "release_please",
            "templates",
            "dependabot_updates",
            "cooldown",
            "pinned_deps",
            "binary_artifacts",
            "sbom",
            "signed_releases",
            "release_health",
            "dep_review",
            "conventional",
            "actions_pinned_sha",
            "dangerous_workflow",
            "ci_tests_on_pr",
        ),
    ),
    SignalGrant(
        signal="Dependency graph",
        reads="GET …/dependency-graph/compare/{head}...{head}",
        app="contents: read",
        fine_grained="Contents: read",
        classic="repo (public_repo for public repos only)",
        gitea="not available on Gitea",
        checks=("dependency_graph",),
        confirmed=False,
    ),
    SignalGrant(
        signal="Repository administration",
        reads=(
            "GET …/branches/{default}/protection[/required_signatures], "
            "…/actions/permissions/workflow, …/vulnerability-alerts, …/automated-security-fixes"
        ),
        app="administration: read",
        fine_grained="Administration: read",
        classic="repo (as a repository admin)",
        gitea="read:repository (repository admin)",
        checks=(
            "branch_protection",
            "signed_commits",
            "workflow_permissions",
            "dependabot_alerts",
            "dependabot_security_updates",
        ),
    ),
    SignalGrant(
        signal="Code scanning",
        reads="GET …/code-scanning/analyses",
        app="security_events: read",
        fine_grained="Code scanning alerts: read",
        classic="security_events (or repo)",
        gitea="not available on Gitea",
        checks=("code_scanning",),
    ),
    SignalGrant(
        signal="Workflow runs",
        reads="GET …/actions/runs",
        app="actions: read",
        fine_grained="Actions: read",
        classic="repo (public_repo for public repos only)",
        gitea="read:repository",
        checks=("ci_workflow_green",),
    ),
    SignalGrant(
        signal="Organization 2FA policy",
        reads="GET /orgs/{o} → two_factor_requirement_enabled (owners only)",
        app="members: read",
        fine_grained="Members: read (organization)",
        classic="read:org (as an organization owner)",
        gitea="not available on Gitea",
        checks=("two_fa",),
        confirmed=False,
    ),
    SignalGrant(
        signal="Pull requests (activity, Hangar's own fix PRs)",
        reads="GET …/pulls",
        app="pull_requests: read",
        fine_grained="Pull requests: read",
        classic="repo (public_repo for public repos only)",
        gitea="read:repository",
        checks=(),
    ),
    SignalGrant(
        signal="Dependabot alert counts",
        reads="GET …/dependabot/alerts",
        app="vulnerability_alerts: read",
        fine_grained="Dependabot alerts: read",
        classic="security_events (or repo)",
        gitea="not available on Gitea",
        checks=(),
    ),
)


@dataclass(frozen=True, slots=True)
class WriteGrant:
    capability: Capability
    remediation: str
    app: tuple[str, ...]  # GitHub App permissions, "<name>: write"
    fine_grained: str
    classic: str
    gitea: str


WRITE_GRANTS: tuple[WriteGrant, ...] = (
    WriteGrant(
        capability=Capability.open_pull_request,
        remediation="Fix PRs (a file committed on a review branch, then a pull request)",
        app=("contents: write", "pull_requests: write"),
        fine_grained="Contents: read and write; Pull requests: read and write",
        classic="repo (public_repo for public repos only)",
        gitea="write:repository",
    ),
    WriteGrant(
        capability=Capability.write_settings,
        remediation=(
            "Settings fixes (turn on Dependabot alerts / security updates, private "
            "vulnerability reporting)"
        ),
        app=("administration: write",),
        fine_grained="Administration: read and write",
        classic="repo (as a repository admin)",
        gitea="not offered on Gitea (deep-link only)",
    ),
)


def _parse(grant: str) -> tuple[str, str]:
    name, _, level = grant.partition(":")
    return name.strip(), level.strip()


def manifest_permissions(writable: bool) -> dict[str, str]:
    """The App manifest's ``default_permissions`` for a read-only or writable connection.

    Read-only asks for exactly the read set the signals need. Writable raises exactly the
    permissions :data:`WRITE_GRANTS` names to ``write`` — never anything else.
    """
    perms: dict[str, str] = {}
    for s in SIGNALS:
        name, level = _parse(s.app)
        perms[name] = level
    if writable:
        for w in WRITE_GRANTS:
            for grant in w.app:
                name, level = _parse(grant)
                perms[name] = level
    return perms


def write_grant_for(capability: Capability) -> WriteGrant | None:
    return next((w for w in WRITE_GRANTS if w.capability is capability), None)


def write_capabilities_granted(permissions: dict[str, str] | None) -> set[Capability]:
    """The write capabilities an installation's actual ``permissions`` back (spec 013).

    A capability is backed only when every App permission its :class:`WriteGrant` names is
    ``write`` on the installation. Used so a connection never claims a write tier the App
    cannot exercise (e.g. a writable connect that reused a read-only App)."""
    perms = permissions or {}
    out: set[Capability] = set()
    for w in WRITE_GRANTS:
        if all(perms.get(_parse(g)[0]) == "write" for g in w.app):
            out.add(w.capability)
    return out
