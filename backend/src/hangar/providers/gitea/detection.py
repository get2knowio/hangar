"""Gitea detection heuristics — real, read-only interrogation against Gitea's REST API.

Gitea's API is deliberately GitHub-shaped, so each catalog check maps to the same kind of
read (repo metadata, contents API, branch protection, pulls, releases) the GitHub adapter
uses — just under ``/api/v1`` and without conditional/ETag support (Gitea reads are fetched
fresh each poll). The signals GitHub exposes that OSS Gitea has no equivalent for —
Dependabot/vulnerability alerts, secret scanning, CodeQL code scanning, the Actions
``GITHUB_TOKEN`` permissions model, and an org-wide 2FA-required flag — are reported as
honest ``unknown`` (capability-gated), never a fabricated pass/fail (Constitution VIII).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime

from hangar.domain.models import (
    AlertCounts,
    Capability,
    CIStatus,
    PrMark,
    ProviderConnection,
    PullRequestSummary,
    Repo,
    RepoTrait,
    TraitObservation,
    UnknownReason,
)
from hangar.domain.repo_config import HangarRepoConfig
from hangar.providers import readme_badges
from hangar.providers import traits as facts
from hangar.providers.base import CheckObservation
from hangar.providers.bots import is_bot_login, pr_kind, pr_marks_from
from hangar.providers.gitea.client import _FORBIDDEN, _NOT_FOUND, GiteaClient

# Platform-neutral detection primitives, single-sourced from the GitHub reference adapter
# (workflow-ref parsing, SHA-pin logic, conventional-commit markers, update-bot config
# paths, the release-staleness threshold, and ISO-date parsing all apply unchanged here).
from hangar.providers.github.detection import (
    _BINARY_EXTENSIONS,
    _CONVENTIONAL_ACTIONS,
    _CONVENTIONAL_CONFIGS,
    _DEPENDABOT_CONFIG_FILES,
    _PR_DETAIL_CAP,
    _RELEASE_STALE_DAYS,
    _RENOVATE_CONFIG_FILES,
    _SBOM_FILE_CANDIDATES,
    _extract_refs,
    _has_unpinned_action,
    _parse_dt,
    dockerfile_has_unpinned_base,
    refs_generate_sbom,
    refs_sign_releases,
    workflow_is_dangerous,
    workflow_triggers_on_pr,
)
from hangar.providers.tree import BoundedCache, TreeIndex, build_tree_index, object_id

# Signals GitHub exposes but OSS Gitea has no API for. Always reported as ``unknown`` —
# Hangar cannot determine them on Gitea, so it must not guess (Constitution VIII).
_GITHUB_ONLY_UNKNOWN = (
    "dependabot_alerts",  # no Dependabot / vulnerability-alerts service
    "dependabot_security_updates",  # no Dependabot security-update service
    "dependency_graph",  # no dependency-graph / dependency-review service
    "secret_scanning",  # GitHub Advanced Security only
    "private_vulnerability_reporting",  # no private vulnerability-report intake
    "code_scanning",  # CodeQL / code-scanning analyses only
    "workflow_permissions",  # no GITHUB_TOKEN least-privilege model
    "two_fa",  # no org-wide 2FA-required enforcement flag
)

# Determinable on Gitea in principle, but not yet wired in this designed-for adapter: the
# recursive git-tree read (binary_artifacts) and the branch signed-commit requirement
# (signed_commits). Reported honestly as ``unknown`` rather than a fabricated pass, until
# the Gitea adapter grows those reads (Constitution VIII).
_UNIMPLEMENTED_UNKNOWN = (
    "binary_artifacts",
    "signed_commits",
)

# Candidate paths whose presence satisfies a file-based check. Unlike GitHub (whose own
# license detection drives the ``license`` check from repo metadata), Gitea has no reliable
# SPDX field, so ``license`` is a file-presence check here — honest, if without an SPDX id.
_FILE_CHECKS = {
    "readme": ["README.md", "README.rst", "README"],
    "license": ["LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING"],
    "security_md": ["SECURITY.md", ".github/SECURITY.md"],
    "contributing": [
        "CONTRIBUTING.md",
        ".gitea/CONTRIBUTING.md",
        ".github/CONTRIBUTING.md",
        "docs/CONTRIBUTING.md",
    ],
    "codeowners": ["CODEOWNERS", ".gitea/CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS"],
    "changelog": ["CHANGELOG.md", "CHANGELOG"],
    "lockfile": [
        "poetry.lock",
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "bun.lock",
        "bun.lockb",
        "uv.lock",
        "Cargo.lock",
        # Go, Ruby, PHP and Pipenv (#274) — after the older ecosystems so a repo that has one
        # of those answers first; with a tree, every candidate is an in-memory lookup.
        "go.sum",
        "Gemfile.lock",
        "composer.lock",
        "Pipfile.lock",
    ],
    "release_please": ["release-please-config.json", ".release-please-manifest.json"],
    "templates": [
        ".gitea/ISSUE_TEMPLATE/config.yml",
        ".gitea/ISSUE_TEMPLATE",
        ".gitea/PULL_REQUEST_TEMPLATE.md",
        ".github/ISSUE_TEMPLATE",
        ".github/PULL_REQUEST_TEMPLATE.md",
    ],
    "dependabot_updates": _DEPENDABOT_CONFIG_FILES + _RENOVATE_CONFIG_FILES,
}

# Gitea Actions reads workflows from .gitea/workflows; many repos mirror GitHub's location.
_WORKFLOW_DIRS = (".gitea/workflows", ".github/workflows")
# ci_workflow_green's evidence when no CI is configured (#275).
_NO_CI_CONFIGURED = (
    f"No workflows in {' or '.join(_WORKFLOW_DIRS)} and no commit status on the default branch"
)

# Every path detection looks up by name; the tree index keeps only these (issue #226).
_TREE_PATHS = frozenset(
    [p for paths in _FILE_CHECKS.values() for p in paths]
    + _SBOM_FILE_CANDIDATES
    + list(_CONVENTIONAL_CONFIGS)
    + ["Dockerfile", ".hangar.json", readme_badges.RUST_MARKER]
    # Root package manifests for the ``package_manifest`` fact (spec 018): presence only.
    + list(facts.MANIFEST_PATHS)
)


# One tree index per repo and decoded config/workflow files, across all connections (#226).
_TREE_CACHE_MAX = 10_000
_BLOB_CACHE_MAX = 20_000
# Files longer than this are decoded but not remembered (workflow and config files are small).
_BLOB_TEXT_CACHE_MAX_CHARS = 256 * 1024


@dataclass(slots=True)
class GiteaReadCache:
    """What one Gitea adapter remembers between polls (#226). Both maps are content-addressed:
    ``trees`` keys a repo's tree index by the head commit it was read at, ``blobs`` keys a
    file's text by its blob SHA. An entry is valid for as long as that SHA, so an unchanged
    head costs no tree read and an unchanged file no content read. Gitea sends no ETags, so
    this is the only way an unchanged repository costs less than a changed one. Bounded LRU,
    connection-scoped keys; memory-only."""

    trees: BoundedCache[tuple[str, str], tuple[str, TreeIndex]] = field(
        default_factory=lambda: BoundedCache(_TREE_CACHE_MAX)
    )
    blobs: BoundedCache[tuple[str, str], tuple[str | None]] = field(
        default_factory=lambda: BoundedCache(_BLOB_CACHE_MAX)
    )


class _Files:
    """File reads for one Gitea interrogation, answered from the head commit's tree (#226).

    The default-branch head is read once (``branches/{branch}``: its commit id and time);
    its recursive tree answers every presence question, and file text is read through the
    contents API pinned to that commit (``?ref=``) — so the file checks are exactly those of
    ``sha`` (#222). Without a head, or for a path a truncated tree cannot answer, each path
    is probed directly, as before. Gitea sends no ETags, so nothing here is conditional;
    instead the tree and the text of regular files are remembered by SHA (``GiteaReadCache``).
    """

    def __init__(
        self,
        client: GiteaClient,
        owner: str,
        repo: str,
        cid: str = "",
        cache: GiteaReadCache | None = None,
    ) -> None:
        self._client = client
        self._owner = owner
        self._repo = repo
        self._cid = cid
        self._cache = cache if cache is not None else GiteaReadCache()
        self.sha: str | None = None
        self.head_at: datetime | None = None
        self.index: TreeIndex | None = None
        self._root_lock = asyncio.Lock()
        self._root_read = False
        self._root: str | None = None
        self._root_names: frozenset[str] | None = None
        # Whether a workflow directory holds a workflow file, as ``workflow_texts`` read it:
        # present | absent | unknown (spec 018).
        self.workflows_state = "unknown"

    @property
    def _ref(self) -> dict[str, str] | None:
        return {"ref": self.sha} if self.sha else None

    async def load_head(self, branch: str) -> None:
        data = await self._client.get(f"/repos/{self._owner}/{self._repo}/branches/{branch}")
        if isinstance(data, dict):
            commit = data.get("commit") or {}
            self.sha = object_id(commit.get("id"))
            self.head_at = _parse_dt(commit.get("timestamp"))

    async def load_tree(self) -> None:
        if self.sha is None:
            return
        key = (self._cid, self._repo)
        hit = self._cache.trees.get(key)
        if hit is not None and hit[0] == self.sha:
            self.index = hit[1]
            return
        tree = await self._client.get(
            f"/repos/{self._owner}/{self._repo}/git/trees/{self.sha}", {"recursive": "true"}
        )
        if not isinstance(tree, dict) or not isinstance(tree.get("tree"), list):
            return  # unreadable: every path is probed directly
        items = tree["tree"]
        total = tree.get("total_count")
        # Gitea pages a tree: a listing that is truncated or shorter than its total count is
        # partial, so an absence in it is not known (never a fabricated fail).
        partial = bool(tree.get("truncated")) or (isinstance(total, int) and total > len(items))
        self.index = build_tree_index(
            items,
            truncated=partial,
            paths=_TREE_PATHS,
            workflow_dirs=_WORKFLOW_DIRS,
            binary_extensions=_BINARY_EXTENSIONS,
        )
        self._cache.trees.put(key, (self.sha, self.index))

    async def _without_tree(self) -> str | None:
        """With no tree to answer from, one root-directory read settles every direct read
        that would follow (#226): ``absent`` | ``forbidden`` | None (read each path).

        Gitea grants code access per repository, never per path, and every path lives under
        the root: a 404 on the root directory at this ref (an empty repository, a missing
        branch) or an empty root listing means each path read would 404 too, and a 403 means
        each would 403. The outcome is the per-path reads' own, at one request instead of
        ~50. A non-empty root listing settles nothing: each path is read as before.
        """
        async with self._root_lock:
            if not self._root_read:
                root = await self._client.get(
                    f"/repos/{self._owner}/{self._repo}/contents", self._ref
                )
                if root is _NOT_FOUND or root == []:
                    self._root = "absent"
                elif root is _FORBIDDEN:
                    self._root = "forbidden"
                elif isinstance(root, list):
                    self._root_names = frozenset(
                        str(item.get("name")) for item in root if isinstance(item, dict)
                    )
                self._root_read = True
            return self._root

    def known_presence(self, path: str) -> bool | None:
        """Whether ``path`` exists as far as reads ALREADY made settle it — never a probe:
        the tree index, else a root listing that was read (for a root path), else None."""
        if self.index is not None:
            return self.index.lookup(path)
        if not self._root_read or self._root == "forbidden":
            return None
        if self._root == "absent":
            return False
        if self._root_names is not None and "/" not in path:
            return path in self._root_names
        return None

    async def exists(self, path: str) -> str:
        """``present`` | ``absent`` | ``unknown`` (a 401/403 on the direct read)."""
        if self.index is not None:
            known = self.index.lookup(path)
            if known is not None:
                return "present" if known else "absent"
        elif (settled := await self._without_tree()) is not None:
            return "absent" if settled == "absent" else "unknown"
        r = await self._client.get(f"/repos/{self._owner}/{self._repo}/contents/{path}", self._ref)
        if r is _FORBIDDEN:
            return "unknown"
        return "absent" if r is _NOT_FOUND else "present"

    async def read_text(self, path: str) -> str | None:
        return (await self.read_text_state(path))[1]

    async def read_text_state(self, path: str) -> tuple[str, str | None]:
        """``read_text`` plus whether the file is there (``present`` | ``absent`` |
        ``unknown``), from the same reads (spec 018)."""
        if self.index is not None:
            known = self.index.lookup(path)
            if known is False:
                return "absent", None
            if known:
                entry = self.index.entries[path]
                if entry.type == "tree":
                    return "absent", None
                if entry.is_regular_file:
                    return "present", await self._file_text(path, entry.sha)
        elif (settled := await self._without_tree()) is not None:
            # every path is absent, or every read is forbidden
            return ("absent" if settled == "absent" else "unknown"), None
        data = await self._client.get(
            f"/repos/{self._owner}/{self._repo}/contents/{path}", self._ref
        )
        if data is _NOT_FOUND or isinstance(data, list):
            return "absent", None
        if not isinstance(data, dict):
            return "unknown", None
        return "present", _decode(data)

    async def _file_text(self, path: str, sha: str) -> str | None:
        """A regular file's text, remembered by (connection, blob SHA): the tree read at the
        head commit names the blob, and a blob never changes (#226). Read on a miss through
        the contents API pinned to the head commit, exactly as before; a 404/403 is not
        remembered."""
        sha_id = object_id(sha)
        if sha_id is None:
            return await _read_text(self._client, self._owner, self._repo, path, self._ref)
        key = (self._cid, sha_id)
        hit = self._cache.blobs.get(key)
        if hit is not None:
            return hit[0]
        data = await self._client.get(
            f"/repos/{self._owner}/{self._repo}/contents/{path}", self._ref
        )
        if not isinstance(data, dict):
            return None
        text = _decode(data)
        if text is None or len(text) <= _BLOB_TEXT_CACHE_MAX_CHARS:
            self._cache.blobs.put(key, (text,))
        return text

    async def workflow_texts(self) -> list[str]:
        if self.index is not None and not self.index.truncated:
            self.workflows_state = "present" if self.index.workflows else "absent"
            texts = [await self._file_text(path, entry.sha) for path, entry in self.index.workflows]
            return [t for t in texts if t]
        if self.index is None and (settled := await self._without_tree()) is not None:
            self.workflows_state = "absent" if settled == "absent" else "unknown"
            return []  # no workflow directory, or none readable
        listed, self.workflows_state = await _workflow_listing(
            self._client, self._owner, self._repo, self._ref
        )
        return listed


async def interrogate_repo(
    client: GiteaClient,
    connection: ProviderConnection,
    repo_ref: str,
    previous: Repo | None = None,
    cache: GiteaReadCache | None = None,
) -> Repo | None:
    """Interrogate one Gitea repo into a normalized snapshot.

    Returns ``None`` when the repo is unreadable (404/403) so the caller keeps any cached
    snapshot rather than overwriting it with an empty one (Constitution VI).
    """
    owner = connection.owner
    granted = connection.granted_capabilities

    repo_data = await client.get(f"/repos/{owner}/{repo_ref}")
    if not isinstance(repo_data, dict):
        return None  # 404/403 → repo unreadable on this connection

    default_branch = repo_data.get("default_branch") or "main"
    description = repo_data.get("description") or ""

    fails: list[str] = []
    # Platform gaps are `unavailable`; reads this adapter has not wired are `not_evaluated`
    # (and left out of `evaluated`) — each says why, never a fabricated pass (#204).
    unknowns: dict[str, UnknownReason] = {
        **dict.fromkeys(_GITHUB_ONLY_UNKNOWN, UnknownReason.unavailable),
        **dict.fromkeys(_UNIMPLEMENTED_UNKNOWN, UnknownReason.not_evaluated),
    }
    evaluated: set[str] = {"default_branch", "description"}
    if default_branch != "main":
        fails.append("default_branch")

    # The default-branch head, read first: its tree answers file presence in one read and
    # every file read is pinned to it, so the snapshot names its revision (#222, #226).
    files = _Files(client, owner, repo_ref, connection.id, cache)
    await files.load_head(default_branch)
    if Capability.read_files in granted:
        await files.load_tree()

    signals = _FactSignals()
    # Repo-specific evidence a detector recorded (e.g. why CI fails, why a badge fails).
    details: dict[str, str] = {}
    (
        dyn_fails,
        dyn_unknowns,
        dyn_evaluated,
        open_prs,
        bot_prs,
        ci,
        release_pending,
        pulls,
        has_topics,
        pr_marks,
    ) = await _dynamic_checks(
        client,
        owner,
        repo_ref,
        default_branch,
        granted,
        files,
        _body_topics(repo_data),
        signals,
        details,
    )
    # "Description & topics set" — both are required (matches the catalog evidence string).
    if not (description and has_topics):
        fails.append("description")

    # The repo's committed .hangar.json opt-outs. Gated on file reads; unreadable → {}.
    suppressions: dict[str, str] = {}
    if Capability.read_files in granted:
        suppressions = await _read_suppressions(files)

    fails += dyn_fails
    unknowns.update(dyn_unknowns)
    evaluated |= dyn_evaluated

    # readme_badges (catalog v2, #263): last, so it cross-checks this interrogation's own
    # findings. The README text comes from the SHA-keyed blob cache (#226). Gitea reports no
    # SPDX id and has no code scanning, so a License or CodeQL badge cannot be confirmed here
    # and reads as unknown rather than a guessed pass.
    outcome, reason, detail = await readme_badges.detect(
        files,
        can_files=Capability.read_files in granted,
        fails=set(fails),
        unknowns=set(unknowns),
        evaluated=evaluated,
        license_spdx=None,
    )
    evaluated.add(readme_badges.CHECK_ID)
    if outcome == "fail":
        fails.append(readme_badges.CHECK_ID)
    elif outcome == "unknown":
        unknowns[readme_badges.CHECK_ID] = reason or UnknownReason.undeterminable
    if detail:
        details[readme_badges.CHECK_ID] = detail
    return Repo(
        id=repo_ref,
        connection_id=connection.id,
        description=description,
        default_branch=default_branch,
        open_prs=open_prs,
        bot_prs=bot_prs,
        ci_status=ci,
        alerts=AlertCounts(),  # OSS Gitea has no vulnerability-alert feed
        release_pending_days=release_pending,
        fails=sorted(set(fails)),
        unknowns=sorted(set(unknowns) - set(fails)),
        evaluated=sorted(evaluated),
        unknown_reasons={k: v for k, v in unknowns.items() if k not in fails},
        suppressions=suppressions,
        license_spdx=None,  # Gitea exposes no reliable SPDX id
        pull_requests=[PullRequestSummary(**d) for d in pulls],
        pr_marks=pr_marks,
        provider_repo_id=str(repo_data["id"]) if repo_data.get("id") is not None else None,
        observed_revision=files.sha,
        check_details=details,
        traits=_traits(
            signals, files, can_files=Capability.read_files in granted, repo_data=repo_data
        ),
    )


@dataclass(slots=True)
class _FactSignals:
    """What the detector groups observed that a repository fact rests on (spec 018)."""

    dockerfile: str = "unknown"  # present | absent | unknown
    release: str = "unread"  # present | absent | forbidden | unread


# Gitea's repository read does not say whether the owner is an organization, and Gitea has no
# org 2FA flag either: the fact is honestly undetermined here (``two_fa`` keeps its own
# ``unavailable`` reason).
_ORG_OWNED_UNAVAILABLE = TraitObservation(
    value=None,
    evidence="Gitea's repository read does not say whether the owner is an organization",
    reason=UnknownReason.unavailable,
)


def _traits(
    signals: _FactSignals, files: _Files, *, can_files: bool, repo_data: dict
) -> dict[RepoTrait, TraitObservation]:
    """The repository facts, from reads this interrogation already made (spec 018)."""
    dirs = " or ".join(_WORKFLOW_DIRS)
    if can_files:
        docker = facts.dockerfile(signals.dockerfile, files.sha)
        workflows = facts.workflows(files.workflows_state, files.sha, dirs)
        manifest = facts.package_manifest(
            {p: files.known_presence(p) for p in facts.MANIFEST_PATHS}, files.sha
        )
    else:
        docker = facts.dockerfile("no_grant", files.sha)
        workflows = facts.workflows("no_grant", files.sha, dirs)
        manifest = facts.package_manifest({}, files.sha, no_grant=True)
    return facts.assemble(
        dockerfile_fact=docker,
        workflows_fact=workflows,
        releases_fact=facts.releases(signals.release),
        manifest_fact=manifest,
        org_fact=_ORG_OWNED_UNAVAILABLE,
        public_fact=facts.public(_visibility(repo_data)),
    )


def _visibility(repo_data: dict) -> str | None:
    """``public`` / ``private`` / ``internal`` from Gitea's repository body (its ``private``
    and ``internal`` flags); None when it does not carry ``private``. A repository that is not
    itself private but whose owner is a private or limited organization (``owner.visibility``,
    when the body carries it) is not public either: ``owner-private`` / ``owner-limited``."""
    private = repo_data.get("private")
    if not isinstance(private, bool):
        return None
    if private:
        return "private"
    if repo_data.get("internal") is True:
        return "internal"
    owner = repo_data.get("owner")
    owner_visibility = owner.get("visibility") if isinstance(owner, dict) else None
    if owner_visibility in ("private", "limited"):
        return f"owner-{owner_visibility}"
    return "public"


def _body_topics(repo_data: dict) -> list | None:
    """The topics the repository body carries (recent Gitea versions include ``topics``), or None
    when it carries no list — then the topics endpoint is read, as before (#226)."""
    topics = repo_data.get("topics")
    return topics if isinstance(topics, list) else None


async def _dynamic_checks(
    client: GiteaClient,
    owner: str,
    repo_ref: str,
    default_branch: str,
    granted: set[Capability],
    files: _Files,
    body_topics: list | None = None,
    signals: _FactSignals | None = None,
    details: dict[str, str] | None = None,
) -> tuple[
    list[str],
    dict[str, UnknownReason],
    set[str],
    int,
    int,
    CIStatus,
    int | None,
    list[dict],
    bool,
    dict[str, PrMark],
]:
    """Every check that is read fresh each poll. A 403 on any resource yields ``unknown``
    for the affected check(s) rather than aborting the snapshot (Constitution VI/VIII)."""
    sig = signals if signals is not None else _FactSignals()
    fails: list[str] = []
    unknowns: dict[str, UnknownReason] = {}
    evaluated: set[str] = set()  # check ids each group evaluates, recorded as it runs

    def _unknown(reason: UnknownReason, *check_ids: str) -> None:
        for cid in check_ids:
            unknowns[cid] = reason

    can_files = Capability.read_files in granted
    can_settings = Capability.read_settings in granted

    open_prs = bot_prs = 0
    pull_details: list[dict] = []
    pr_marks: dict[str, PrMark] = {}
    ci = CIStatus.none
    no_status = False  # the status read answered, and no status was ever reported on the head
    release_pending: int | None = None
    has_topics = False
    # Workflow/file signals for the multi-read checks, combined once after the gather.
    sbom_wf = signing_wf = sbom_file = False
    # The workflow directories could not be listed (spec 018 review): the workflow-derived
    # checks are unknown — never a pass by vacuity, never a fail for what went unread.
    workflows_unread = False

    async def _present(path: str) -> bool:
        return await files.exists(path) == "present"

    async def _files_group() -> None:
        nonlocal sbom_file
        evaluated.update([*_FILE_CHECKS, "cooldown", "pinned_deps"])
        if not can_files:
            _unknown(UnknownReason.missing_permission, *_FILE_CHECKS, "cooldown", "pinned_deps")
            return

        async def _one(check_id: str, candidates: list[str]) -> tuple[str, str]:
            for path in candidates:
                manifest = facts.MANIFEST_OF_LOCKFILE.get(path)
                if manifest is not None and files.known_presence(manifest) is False:
                    continue  # its ecosystem's manifest is absent: nothing for it to lock
                state = await files.exists(path)
                if state != "absent":  # "present", or "unknown" (401/403 on the read)
                    return check_id, state
            return check_id, "absent"

        statuses = dict(await asyncio.gather(*(_one(c, p) for c, p in _FILE_CHECKS.items())))
        for cid, st in statuses.items():
            if st == "unknown":  # 403 on a direct read the tree could not answer
                _unknown(UnknownReason.missing_permission, cid)
            elif st == "absent":
                fails.append(cid)

        # cooldown is keyed off the update-bot config so a repo with no bot fails once.
        if statuses.get("dependabot_updates") == "unknown":
            _unknown(UnknownReason.missing_permission, "cooldown")
        elif statuses.get("dependabot_updates") == "absent":
            fails.append("cooldown")
        elif not await _has_cooldown(files):
            fails.append("cooldown")

        # pinned_deps: committed Dockerfile base image(s) pinned by @sha256 digest. The same
        # read records whether there is a Dockerfile at all (the check's applicability).
        sig.dockerfile, docker = await files.read_text_state("Dockerfile")
        if sig.dockerfile == "unknown":
            # Whether there is a Dockerfile could not be read: nothing was inspected, so no
            # result — even when an operator override says the check applies.
            _unknown(UnknownReason.missing_permission, "pinned_deps")
        elif sig.dockerfile == "present" and docker is None:
            _unknown(UnknownReason.undeterminable, "pinned_deps")  # there, but unreadable
        elif docker is not None and dockerfile_has_unpinned_base(docker):
            fails.append("pinned_deps")

        # sbom: a committed SBOM file (workflow marker is the other half, combined below).
        for cand in _SBOM_FILE_CANDIDATES:
            if await _present(cand):
                sbom_file = True
                break

    async def _branch_protection_group() -> None:
        evaluated.add("branch_protection")
        if not can_settings:
            _unknown(UnknownReason.missing_permission, "branch_protection")
            return
        prot = await client.get(f"/repos/{owner}/{repo_ref}/branch_protections/{default_branch}")
        if prot is _FORBIDDEN:
            _unknown(UnknownReason.missing_permission, "branch_protection")
        elif prot is _NOT_FOUND:
            fails.append("branch_protection")

    async def _topics_group() -> None:
        nonlocal has_topics
        if body_topics is not None:  # the repository body already lists them (#226)
            has_topics = bool(body_topics)
            return
        data = await client.get(f"/repos/{owner}/{repo_ref}/topics")
        if isinstance(data, dict):
            has_topics = bool(data.get("topics"))

    async def _workflows_group() -> None:
        nonlocal sbom_wf, signing_wf, workflows_unread
        evaluated.update(
            [
                "dep_review",
                "conventional",
                "actions_pinned_sha",
                "dangerous_workflow",
                "ci_tests_on_pr",
            ]
        )
        if not can_files:
            _unknown(
                UnknownReason.missing_permission,
                "dep_review",
                "conventional",
                "actions_pinned_sha",
                "dangerous_workflow",
                "ci_tests_on_pr",
            )
            return
        texts = await files.workflow_texts()
        if files.workflows_state == "unknown":
            # No workflow directory could be listed: nothing to read (a refused listing is not
            # "no workflows"). conventional can still pass on a commitlint config file.
            workflows_unread = True
            _unknown(
                UnknownReason.undeterminable,
                "dep_review",
                "actions_pinned_sha",
                "dangerous_workflow",
                "ci_tests_on_pr",
            )
            for p in _CONVENTIONAL_CONFIGS:
                if await _present(p):
                    return
            _unknown(UnknownReason.undeterminable, "conventional")
            return
        refs = [r for t in texts for r in _extract_refs(t)]
        if not any("dependency-review-action" in r for r in refs):
            fails.append("dep_review")
        has_conv = any(any(a in r for a in _CONVENTIONAL_ACTIONS) for r in refs)
        if not has_conv:
            for p in _CONVENTIONAL_CONFIGS:
                if await _present(p):
                    has_conv = True
                    break
        if not has_conv:
            fails.append("conventional")
        if _has_unpinned_action(refs):
            fails.append("actions_pinned_sha")
        if workflow_is_dangerous(texts):
            fails.append("dangerous_workflow")
        if not workflow_triggers_on_pr(texts):
            fails.append("ci_tests_on_pr")
        sbom_wf = refs_generate_sbom(refs)
        signing_wf = refs_sign_releases(refs)

    async def _release_group() -> None:
        nonlocal release_pending
        evaluated.add("release_health")
        release_pending, sig.release, unread = await _release_pending_days(
            client, owner, repo_ref, files.head_at
        )
        if unread is not None:
            # The latest release (or a date to measure from) could not be read: "no answer" is
            # not "no unreleased commits".
            _unknown(unread, "release_health")
        elif release_pending is not None and release_pending >= _RELEASE_STALE_DAYS:
            fails.append("release_health")

    async def _pulls_group() -> None:
        nonlocal open_prs, bot_prs, pull_details, pr_marks
        open_prs, bot_prs, pull_details, pr_marks = await _pull_data(client, owner, repo_ref)

    async def _ci_group() -> None:
        nonlocal ci, no_status
        evaluated.add("ci_workflow_green")
        ci, no_status = await _ci_status(client, owner, repo_ref, default_branch)
        if ci is CIStatus.fail:
            fails.append("ci_workflow_green")
        # No status to judge is decided after the gather, against the workflow listing (#275).

    await asyncio.gather(
        _files_group(),
        _branch_protection_group(),
        _topics_group(),
        _workflows_group(),
        _release_group(),
        _pulls_group(),
        _ci_group(),
    )

    # Combine multi-read checks once, after the gather (race-free). Gitea has no
    # signature-asset feed, so signed_releases rides on the workflow signing signal only.
    evaluated.update(["sbom", "signed_releases"])
    if can_files:
        if sbom_file or sbom_wf:
            pass
        elif workflows_unread:
            _unknown(UnknownReason.undeterminable, "sbom")
        else:
            fails.append("sbom")
        if signing_wf:
            pass
        elif workflows_unread:
            _unknown(UnknownReason.undeterminable, "signed_releases")
        else:
            fails.append("signed_releases")
    else:
        _unknown(UnknownReason.missing_permission, "sbom", "signed_releases")

    # ci_workflow_green with no status to judge (#275): no workflow in any workflow directory
    # and no commit status ever reported on the head means no CI is configured — the catalog
    # counts that as a fail. Only when both reads answered: an unreadable listing or status, a
    # pending status, or workflows that have not reported yet leave it honestly unknown (never
    # a fail for what went unread). Both reads were already made; this costs no request.
    if ci is CIStatus.none:
        if no_status and files.workflows_state == "absent":
            fails.append("ci_workflow_green")
            if details is not None:
                details["ci_workflow_green"] = _NO_CI_CONFIGURED
        else:
            _unknown(UnknownReason.undeterminable, "ci_workflow_green")

    return (
        fails,
        unknowns,
        evaluated,
        open_prs,
        bot_prs,
        ci,
        release_pending,
        pull_details,
        has_topics,
        pr_marks,
    )


async def _read_text(
    client: GiteaClient, owner: str, repo: str, path: str, ref: dict[str, str] | None = None
) -> str | None:
    data = await client.get(f"/repos/{owner}/{repo}/contents/{path}", ref)
    if not isinstance(data, dict):
        return None
    return _decode(data)


def _decode(data: dict) -> str | None:
    """A contents-API file body's decoded text (None when it carries no base64 content)."""
    import base64

    if data.get("encoding") == "base64" and data.get("content"):
        try:
            return base64.b64decode(data["content"]).decode("utf-8", "replace")
        except ValueError:
            return None
    return None


async def _read_suppressions(files: _Files) -> dict[str, str]:
    """Read + parse the repo's ``.hangar.json`` into a {check_id: reason} suppression map.

    Fail-safe: an absent file, a 403, or malformed content all yield ``{}`` — never an
    exception. Parsing is contained in ``HangarRepoConfig.parse`` (drops unknown ids).
    """
    raw = await files.read_text(".hangar.json")
    if raw is None:
        return {}
    config = HangarRepoConfig.parse(raw)
    return config.suppressions() if config else {}


async def _has_cooldown(files: _Files) -> bool:
    """Whether the present update-bot config declares a cooldown (Dependabot ``cooldown:`` or
    Renovate ``minimumReleaseAge``/``stabilityDays``) — a lightweight substring check."""
    for path in _DEPENDABOT_CONFIG_FILES:
        content = await files.read_text(path)
        if content is not None:
            return "cooldown" in content
    for path in _RENOVATE_CONFIG_FILES:
        content = await files.read_text(path)
        if content is not None:
            return "minimumReleaseAge" in content or "stabilityDays" in content
    return False


async def _workflow_texts(
    client: GiteaClient, owner: str, repo: str, ref: dict[str, str] | None = None
) -> list[str]:
    """The text of every workflow file across the workflow directories (.gitea + .github).

    Callers derive action refs (``_extract_refs``) and the shared content heuristics
    (dangerous-workflow, PR trigger, SBOM/signing markers) from these texts.
    """
    return (await _workflow_listing(client, owner, repo, ref))[0]


async def _workflow_listing(
    client: GiteaClient, owner: str, repo: str, ref: dict[str, str] | None = None
) -> tuple[list[str], str]:
    """``_workflow_texts`` plus whether any workflow directory holds a workflow file
    (``present`` | ``absent`` | ``unknown``: a listing was refused or unusable), from the same
    listings (spec 018)."""
    texts: list[str] = []
    found = False
    unsettled = False
    for wf_dir in _WORKFLOW_DIRS:
        listing = await client.get(f"/repos/{owner}/{repo}/contents/{wf_dir}", ref)
        if not isinstance(listing, list):
            unsettled = unsettled or listing is not _NOT_FOUND
            continue
        for item in listing:
            name = item.get("name", "")
            if item.get("type") != "file" or not name.endswith((".yml", ".yaml")):
                continue
            found = True
            text = await _read_text(client, owner, repo, item["path"], ref)
            if text:
                texts.append(text)
    return texts, "present" if found else ("unknown" if unsettled else "absent")


async def _release_pending_days(
    client: GiteaClient, owner: str, repo: str, head_dt: datetime | None
) -> tuple[int | None, str, UnknownReason | None]:
    """Days of unreleased commits = default-branch HEAD date − latest release date, what the
    read said about releases (``present`` | ``absent`` | ``forbidden`` | ``unread``) for the
    ``publishes_releases`` fact (spec 018), and why ``release_health`` cannot be decided (or
    None when it can).

    Days are None when there is no release or HEAD is not ahead of it. ``head_dt`` is the head
    commit's timestamp from the branch read the interrogation made first (``_Files``). A refused
    read is ``missing_permission``; an unusable answer, or a side with no date, is
    ``undeterminable`` — never a pass for "nothing unreleased" (Constitution VIII).
    """
    rel = await client.get(f"/repos/{owner}/{repo}/releases/latest")
    if not isinstance(rel, dict):
        if rel is _NOT_FOUND:
            return None, "absent", None
        if rel is _FORBIDDEN:
            return None, "forbidden", UnknownReason.missing_permission
        return None, "unread", UnknownReason.undeterminable
    rel_dt = _parse_dt(rel.get("published_at"))
    if rel_dt is None or head_dt is None:
        return None, "present", UnknownReason.undeterminable
    if head_dt <= rel_dt:
        return None, "present", None
    return (head_dt - rel_dt).days, "present", None


_MAX_PAGES = 10
_PULL_PAGE_SIZE = 50


async def _pull_data(
    client: GiteaClient, owner: str, repo: str
) -> tuple[int, int, list[dict], dict[str, PrMark]]:
    """Open-PR count, dependency-bot count, recent PR details (Gitea page/limit paging) and a
    mark per open PR for ordering webhook deliveries (spec 006)."""
    data: list[dict] = []
    for page in range(1, _MAX_PAGES + 1):
        chunk = await client.get(
            f"/repos/{owner}/{repo}/pulls",
            {"state": "open", "sort": "recentupdate", "limit": _PULL_PAGE_SIZE, "page": page},
        )
        if not isinstance(chunk, list) or not chunk:
            break
        data.extend(chunk)
        if len(chunk) < _PULL_PAGE_SIZE:
            break

    bot = sum(1 for pr in data if is_bot_login((pr.get("user") or {}).get("login")))
    details: list[dict] = []
    for pr in data[:_PR_DETAIL_CAP]:
        login = (pr.get("user") or {}).get("login")
        details.append(
            {
                "title": pr.get("title") or "",
                "number": pr.get("number"),
                "url": pr.get("html_url"),
                "kind": pr_kind(login),
                "created_at": pr.get("created_at"),
                "draft": bool(pr.get("draft")),
            }
        )
    return len(data), bot, details, pr_marks_from(data)


async def _ci_status(
    client: GiteaClient, owner: str, repo: str, branch: str
) -> tuple[CIStatus, bool]:
    """Default-branch CI from Gitea's combined commit status (``state`` field), and whether
    the read answered that no status was ever reported (Gitea answers an empty combined status:
    no ``state`` and no ``statuses``) — as opposed to unreadable, or pending."""
    data = await client.get(f"/repos/{owner}/{repo}/commits/{branch}/status")
    if not isinstance(data, dict):
        return CIStatus.none, False
    state = data.get("state")
    if state == "success":
        return CIStatus.passing, False
    if state in ("failure", "error"):
        return CIStatus.fail, False
    statuses = data.get("statuses")
    no_status = not state and (statuses is None or statuses == []) and not data.get("total_count")
    return CIStatus.none, no_status


# --------------------------------------------------------------------------- inventory
# What this adapter reads to decide each catalog check (spec 004). Rendered into
# docs/checks.md and the catalog API; a test fails when a catalog check is missing here or
# when an interrogation's `evaluated` set disagrees with the `evaluated` flags below.
_FILES = Capability.read_files
_NO_FILES = "unknown (missing_permission) without file reads or on a 403"
_NO_WORKFLOWS = (
    f"{_NO_FILES}; undeterminable when the workflow directory cannot be listed (never a "
    "pass by vacuity, never a fail for what went unread)"
)
_NO_DOCKERFILE = (
    "unknown (missing_permission) without file reads or when the `Dockerfile` read is refused; "
    "undeterminable when it is there but unreadable"
)
_UNAVAILABLE = "always unknown (unavailable): OSS Gitea has no equivalent"
_NOT_WIRED = "always unknown (not_evaluated): readable on Gitea in principle, not yet wired"
_WORKFLOWS = "`.gitea/workflows/*` or `.github/workflows/*`"

OBSERVATIONS: dict[str, CheckObservation] = {
    "dependabot_alerts": CheckObservation(
        "No vulnerability-alert service on Gitea",
        None,
        _UNAVAILABLE,
        evaluated=False,
        unknown_reason=UnknownReason.unavailable,
    ),
    "dependabot_security_updates": CheckObservation(
        "No Dependabot security-update service on Gitea",
        None,
        _UNAVAILABLE,
        evaluated=False,
        unknown_reason=UnknownReason.unavailable,
    ),
    "dependency_graph": CheckObservation(
        "No dependency-graph service on Gitea",
        None,
        _UNAVAILABLE,
        evaluated=False,
        unknown_reason=UnknownReason.unavailable,
    ),
    "private_vulnerability_reporting": CheckObservation(
        "No private vulnerability-reporting intake on Gitea",
        None,
        _UNAVAILABLE,
        evaluated=False,
        unknown_reason=UnknownReason.unavailable,
    ),
    "dependabot_updates": CheckObservation(
        "Default-branch tree (one read at the head commit): a Dependabot or Renovate config file exists",
        _FILES,
        _NO_FILES,
    ),
    "cooldown": CheckObservation(
        "Contents of the update-bot config: Dependabot `cooldown:` or Renovate `minimumReleaseAge`/`stabilityDays`; no update bot → fail",
        _FILES,
        _NO_FILES,
    ),
    "lockfile": CheckObservation(
        "Default-branch tree (one read at the head commit): a known lockfile exists (poetry, npm, yarn, pnpm, bun, uv, Cargo, Go `go.sum`, Ruby `Gemfile.lock`, PHP `composer.lock`, Pipenv `Pipfile.lock`, each alongside its manifest). Not applicable without a root package manifest — `package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `Gemfile`, `composer.json` or `Pipfile` (from the same tree)",
        _FILES,
        _NO_FILES,
    ),
    "dep_review": CheckObservation(
        f"{_WORKFLOWS} reference `actions/dependency-review-action`. Workflow presence only (Gitea has no dependency graph). Not applicable when the repo body says the repository is private or internal",
        _FILES,
        _NO_WORKFLOWS,
    ),
    "actions_pinned_sha": CheckObservation(
        f"{_WORKFLOWS}: every `uses:` ref is pinned to a 40-hex commit SHA. Not applicable when there is no workflow file",
        _FILES,
        _NO_WORKFLOWS,
    ),
    "sbom": CheckObservation(
        "A committed SBOM file, or a workflow that runs an SBOM generator", _FILES, _NO_WORKFLOWS
    ),
    "binary_artifacts": CheckObservation(
        "Recursive git-tree scan (not yet wired for Gitea)",
        None,
        _NOT_WIRED,
        evaluated=False,
        unknown_reason=UnknownReason.not_evaluated,
    ),
    "pinned_deps": CheckObservation(
        "`Dockerfile` `FROM` lines pin by `@sha256` digest. Not applicable without a root `Dockerfile` (never a pass by vacuity)",
        _FILES,
        _NO_DOCKERFILE,
    ),
    "release_please": CheckObservation(
        "Default-branch tree (one read at the head commit): `release-please-config.json` or `.release-please-manifest.json` exists",
        _FILES,
        _NO_FILES,
    ),
    "conventional": CheckObservation(
        f"A PR-title/commitlint action in {_WORKFLOWS} or a commitlint config file",
        _FILES,
        _NO_WORKFLOWS,
    ),
    "changelog": CheckObservation(
        "Default-branch tree (one read at the head commit): `CHANGELOG.md` or `CHANGELOG` exists",
        _FILES,
        _NO_FILES,
    ),
    "release_health": CheckObservation(
        "Latest release date vs the default-branch HEAD commit timestamp; fails at ≥ 14 days unreleased. Not applicable when `releases/latest` reports no release",
        None,
        "pass when no commit is unreleased; unknown (missing_permission) when the latest-release read is refused, (undeterminable) when it or the head commit has no usable date",
    ),
    "ci_workflow_green": CheckObservation(
        "Combined commit status of the default branch: `success` → pass; `failure`/`error` → fail. No status and no workflow in `.gitea/workflows` or `.github/workflows` (no CI configured) → fail",
        None,
        "unknown (undeterminable) when workflows exist but have reported no status yet, it is pending, the status or a workflow directory cannot be read, or without file reads",
    ),
    "ci_tests_on_pr": CheckObservation(
        f"{_WORKFLOWS}: at least one workflow triggers `on: pull_request`", _FILES, _NO_WORKFLOWS
    ),
    "signed_releases": CheckObservation(
        f"A signing/provenance action in {_WORKFLOWS} (Gitea exposes no release signature assets). Not applicable when `releases/latest` reports no release",
        _FILES,
        _NO_WORKFLOWS,
    ),
    "branch_protection": CheckObservation(
        "`GET /repos/{o}/{r}/branch_protections/{default}`: 200 → pass, 404 → fail",
        Capability.read_settings,
        "unknown (missing_permission) without settings reads or on a 403",
    ),
    "codeowners": CheckObservation(
        "Default-branch tree (one read at the head commit): `CODEOWNERS` at the root, `.gitea/`, `.github/` or `docs/`",
        _FILES,
        _NO_FILES,
    ),
    "default_branch": CheckObservation(
        "Repo metadata `default_branch` equals `main`", None, "repo unreadable → snapshot kept"
    ),
    "signed_commits": CheckObservation(
        "Branch signed-commit requirement (not yet wired for Gitea)",
        None,
        _NOT_WIRED,
        evaluated=False,
        unknown_reason=UnknownReason.not_evaluated,
    ),
    "security_md": CheckObservation(
        "Default-branch tree (one read at the head commit): `SECURITY.md` at the root or `.github/`",
        _FILES,
        _NO_FILES,
    ),
    "secret_scanning": CheckObservation(
        "No secret-scanning feature on OSS Gitea",
        None,
        _UNAVAILABLE,
        evaluated=False,
        unknown_reason=UnknownReason.unavailable,
    ),
    "code_scanning": CheckObservation(
        "No code-scanning (CodeQL) analyses on OSS Gitea",
        None,
        _UNAVAILABLE,
        evaluated=False,
        unknown_reason=UnknownReason.unavailable,
    ),
    "two_fa": CheckObservation(
        "No org-wide 2FA-required flag on Gitea",
        None,
        _UNAVAILABLE,
        evaluated=False,
        unknown_reason=UnknownReason.unavailable,
    ),
    "workflow_permissions": CheckObservation(
        "No `GITHUB_TOKEN` least-privilege model on Gitea",
        None,
        _UNAVAILABLE,
        evaluated=False,
        unknown_reason=UnknownReason.unavailable,
    ),
    "dangerous_workflow": CheckObservation(
        f"{_WORKFLOWS} free of script-injection and untrusted-checkout patterns. Not applicable when there is no workflow file",
        _FILES,
        _NO_WORKFLOWS,
    ),
    "license": CheckObservation(
        "Default-branch tree (one read at the head commit): `LICENSE`, `LICENSE.md`, `LICENSE.txt` or `COPYING` (no SPDX id on Gitea)",
        _FILES,
        _NO_FILES,
    ),
    "readme": CheckObservation(
        "Default-branch tree (one read at the head commit): `README.md`, `README.rst` or `README`",
        _FILES,
        _NO_FILES,
    ),
    "description": CheckObservation(
        "Repo metadata `description` AND at least one topic (`GET …/topics`)",
        None,
        "an unreadable topics list counts as no topics",
    ),
    "templates": CheckObservation(
        "Default-branch tree (one read at the head commit): issue/PR templates under `.gitea/` or `.github/`",
        _FILES,
        _NO_FILES,
    ),
    "contributing": CheckObservation(
        "Default-branch tree (one read at the head commit): `CONTRIBUTING.md` at the root, `.gitea/`, `.github/` or `docs/`",
        _FILES,
        _NO_FILES,
    ),
    "readme_badges": CheckObservation(
        f"README text (at the head commit, remembered by blob SHA): a `<!-- Badges -->` block under the title, badges in order (release, CI, CodeQL, coverage, security policy, license, then MSRV for a `Cargo.toml` crate), cross-checked against {_WORKFLOWS} and `security_md`; vanity or hard-coded status badges fail",
        _FILES,
        "unknown (missing_permission) without file reads or on a 403; undeterminable when a cross-check cannot be settled — always for a License badge (Gitea reports no SPDX id), a CodeQL badge (no code scanning) or a coverage badge",
    ),
}
