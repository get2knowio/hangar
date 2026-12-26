"""GitHub detection heuristics (research.md §11) — real, read-only interrogation.

Each catalog check maps to a live GitHub read (repo metadata, the default-branch tree and
files, rulesets, org policy, alerts). The primary repo resource is fetched conditionally
(If-None-Match); a ``304`` means the **repo body** is unchanged, so the checks derived from
that body are reused from the previous snapshot — but every other signal (alerts, CI, PRs,
releases, settings, rulesets) is still re-read, because those change without altering the
repo resource's ETag. A check whose required capability/scope is absent — or whose resource
returns ``403`` — yields ``unknown`` rather than a false pass/fail.

Request cost (issue #226, ``docs/sync-cost.md``): the default-branch head commit is read
first and every file question is answered from ONE recursive tree read of that commit (a
truncated tree falls back to direct, commit-pinned reads for what it cannot answer); file
text comes from blobs remembered by SHA; and the volatile reads are conditional, remembering
only the fields decided on, so an unchanged resource costs a ``304``. The head commit is the
snapshot's ``observed_revision`` (issue #222).
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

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
from hangar.providers.tree import TreeIndex, build_tree_index, object_id

if TYPE_CHECKING:
    from datetime import datetime

    from githubkit import GitHub

    from hangar.providers.github.adapter import GitHubAdapter

# A workflow step's ``uses:`` reference. Anchored to the step-key position (start of line,
# optionally after a ``- `` list marker) so a ``run:`` line that merely echoes the word
# "uses:" inside a string is not mistaken for an action reference. Comments are already
# stripped by the caller.
_USES_RE = re.compile(r"""^\s*-?\s*uses:\s*['"]?([^'"\s]+)""")
# A 40-hex git commit SHA (a "pinned" action ref).
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
# Actions/config that indicate conventional-commit / PR-title enforcement.
_CONVENTIONAL_ACTIONS = ("commitlint", "action-semantic-pull-request", "semantic-pull-request")
_CONVENTIONAL_CONFIGS = (
    "commitlint.config.js",
    "commitlint.config.cjs",
    "commitlint.config.mjs",
    ".commitlintrc",
    ".commitlintrc.json",
    ".commitlintrc.yml",
    ".commitlintrc.yaml",
)
# Unreleased-commit age (HEAD − last release, in days) at/above which release_health fails.
_RELEASE_STALE_DAYS = 14

# Checks whose outcome is derived purely from the primary repo resource body. On a 304
# (repo body unchanged) these are carried over from the previous snapshot; everything
# else is always re-evaluated.
_METADATA_CHECKS = frozenset({"license", "description", "default_branch", "secret_scanning"})

# Update-bot config locations. "Version updates configured" (check id ``dependabot_updates``,
# kept stable) passes when EITHER a Dependabot or a Renovate config is present — Hangar tracks
# both, so a Renovate-only repo is not falsely failed for "no version updates".
_DEPENDABOT_CONFIG_FILES = [".github/dependabot.yml", ".github/dependabot.yaml"]
_RENOVATE_CONFIG_FILES = [
    "renovate.json",
    "renovate.json5",
    ".github/renovate.json",
    ".github/renovate.json5",
    ".renovaterc",
    ".renovaterc.json",
    ".renovaterc.json5",
]

# Candidate paths whose presence satisfies a file-based check. (license is determined
# from repo metadata below — GitHub's own license detection — not a filename match.)
_FILE_CHECKS = {
    "readme": ["README.md", "README.rst", "README"],
    "security_md": ["SECURITY.md", ".github/SECURITY.md"],
    "contributing": ["CONTRIBUTING.md", ".github/CONTRIBUTING.md", "docs/CONTRIBUTING.md"],
    "codeowners": ["CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS"],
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
        ".github/ISSUE_TEMPLATE/config.yml",
        ".github/ISSUE_TEMPLATE",
        ".github/PULL_REQUEST_TEMPLATE.md",
    ],
    "dependabot_updates": _DEPENDABOT_CONFIG_FILES + _RENOVATE_CONFIG_FILES,
}

# --------------------------------------------------------------------------------------
# Provider-neutral content heuristics (shared with the Gitea adapter, which imports them).
# Each is a pure function over already-fetched text/refs so both adapters detect the same
# way; the platform reads that feed them live in the adapter-specific groups below.
# --------------------------------------------------------------------------------------

# Attacker-controllable GitHub Actions contexts whose raw interpolation into a step is a
# script-injection vector (Scorecard "Dangerous-Workflow").
_INJECTABLE_RE = re.compile(
    r"\$\{\{\s*github\.(?:"
    r"event\.(?:issue|pull_request|comment|review|discussion|commits|head_commit|"
    r"workflow_run)[\w.\[\]]*\.(?:title|body|message|name|email|label|ref)"
    r"|event\.pages[\w.\[\]]*\.page_name"
    r"|head_ref)\b"
)
# A checkout that pulls the untrusted PR head (dangerous under pull_request_target/workflow_run).
_UNTRUSTED_CHECKOUT_RE = re.compile(
    r"ref:\s*\$\{\{\s*github\.(?:event\.pull_request\.head\.(?:sha|ref)|head_ref)"
)
# A pull_request trigger (excluding pull_request_target, which does NOT gate normal PRs the
# same way and is itself a dangerous-workflow signal).
_PR_TRIGGER_RE = re.compile(r"\bpull_request\b(?!_target)")

_SBOM_ACTION_MARKERS = ("sbom", "cyclonedx", "cdxgen", "syft")
_SBOM_FILE_CANDIDATES = [
    "sbom.json",
    "sbom.spdx.json",
    "sbom.cdx.json",
    "sbom.xml",
    "bom.json",
    "bom.xml",
    ".sbom/bom.json",
]
_SIGNING_ACTION_MARKERS = ("cosign", "sigstore", "slsa-github-generator", "slsa-framework")
_SIGNATURE_ASSET_SUFFIXES = (".sig", ".asc", ".intoto.jsonl", ".sigstore", ".pem.sig")

# Committed executable/compiled outputs that can't be audited from source (Scorecard
# "Binary-Artifacts"). Fonts/images are intentionally excluded — they are not build outputs.
_BINARY_EXTENSIONS = (
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".a",
    ".o",
    ".class",
    ".jar",
    ".war",
    ".ear",
    ".pyc",
    ".pyo",
    ".wasm",
    ".node",
    ".msi",
    ".deb",
    ".rpm",
    ".apk",
    ".dmg",
    ".pkg",
)

_FROM_RE = re.compile(r"^\s*FROM\s+(\S+)(?:\s+AS\s+(\S+))?", re.IGNORECASE)

_WORKFLOW_DIR = ".github/workflows"
# ci_workflow_green's evidence when no CI is configured (#275).
_NO_CI_CONFIGURED = f"No workflows in {_WORKFLOW_DIR} and no Actions run on the default branch"
_SUPPRESSIONS_FILE = ".hangar.json"
_DOCKERFILE = "Dockerfile"
# Every path detection looks up by name; the tree index keeps only these (issue #226).
_TREE_PATHS = frozenset(
    [p for paths in _FILE_CHECKS.values() for p in paths]
    + _SBOM_FILE_CANDIDATES
    + list(_CONVENTIONAL_CONFIGS)
    + [_DOCKERFILE, _SUPPRESSIONS_FILE, readme_badges.RUST_MARKER]
    # Root package manifests for the ``package_manifest`` fact (spec 018): presence only,
    # filtered in memory from the one tree already read — no blob is read for them.
    + list(facts.MANIFEST_PATHS)
)


def _extract_refs(text: str) -> list[str]:
    """All ``uses:`` action references in one workflow file's text (comments stripped)."""
    refs: list[str] = []
    for line in text.splitlines():
        m = _USES_RE.match(line.split("#", 1)[0])
        if m:
            refs.append(m.group(1))
    return refs


def _on_block(text: str) -> str:
    """The body of a workflow's top-level ``on:`` block (inline and nested forms).

    Returns just the trigger section so a ``pull_request`` mention inside a job step
    (e.g. ``github.event.pull_request.number``) isn't mistaken for a trigger.
    """
    out: list[str] = []
    capturing = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line:
            continue
        m = re.match(r"^on\s*:(.*)$", line)  # top-level key (no indentation)
        if m:
            capturing = True
            out.append(m.group(1))
            continue
        if capturing:
            if re.match(r"^\S", line):  # next top-level key ends the on: block
                break
            out.append(line)
    return "\n".join(out)


def workflow_is_dangerous(texts: list[str]) -> bool:
    """True if any workflow shows a Scorecard 'dangerous workflow' pattern.

    (1) an attacker-controlled context interpolated into a step (script injection), or
    (2) a ``pull_request_target`` / ``workflow_run`` trigger that checks out the PR head
    ref — running untrusted code with the base repo's write token/secrets ("pwn request").
    """
    for text in texts:
        if _INJECTABLE_RE.search(text):
            return True
        on = _on_block(text)
        if ("pull_request_target" in on or "workflow_run" in on) and _UNTRUSTED_CHECKOUT_RE.search(
            text
        ):
            return True
    return False


def workflow_triggers_on_pr(texts: list[str]) -> bool:
    """True if any workflow is triggered by ``pull_request`` (CI gates PRs — Scorecard CI-Tests)."""
    return any(_PR_TRIGGER_RE.search(_on_block(t)) for t in texts)


def refs_generate_sbom(refs: list[str]) -> bool:
    """True if a workflow references an SBOM-generating action/tool."""
    return any(any(m in r.lower() for m in _SBOM_ACTION_MARKERS) for r in refs)


def refs_sign_releases(refs: list[str]) -> bool:
    """True if a workflow references release-signing / provenance tooling."""
    return any(any(m in r.lower() for m in _SIGNING_ACTION_MARKERS) for r in refs)


def release_assets_signed(assets: list) -> bool:
    """True if a release carries signature/provenance assets (``.sig``/``.asc``/in-toto)."""
    for a in assets:
        name = (a.get("name") or "").lower() if isinstance(a, dict) else ""
        if name.endswith(_SIGNATURE_ASSET_SUFFIXES) or "provenance" in name or "intoto" in name:
            return True
    return False


def dockerfile_has_unpinned_base(text: str) -> bool:
    """True if any Dockerfile ``FROM`` pulls a registry image without a ``@sha256:`` digest.

    Multi-stage aliases (``FROM builder``), ``scratch``, and build-arg images (``FROM $BASE``)
    are not registry pulls and are skipped.
    """
    stages: set[str] = set()
    unpinned = False
    for raw in text.splitlines():
        m = _FROM_RE.match(raw.split("#", 1)[0])
        if not m:
            continue
        image, alias = m.group(1), m.group(2)
        if alias:
            stages.add(alias.lower())
        low = image.lower()
        if low == "scratch" or low in stages or image.startswith("$"):
            continue
        if "@sha256:" not in image:
            unpinned = True
    return unpinned


def tree_has_binaries(tree_items: list) -> bool:
    """True if any blob in a recursive git tree is a committed executable/compiled binary."""
    for it in tree_items:
        if isinstance(it, dict) and it.get("type") == "blob":
            if (it.get("path") or "").lower().endswith(_BINARY_EXTENSIONS):
                return True
    return False


async def interrogate_repo(
    adapter: GitHubAdapter,
    gh: GitHub,
    connection: ProviderConnection,
    repo_ref: str,
    previous: Repo | None = None,
) -> Repo | None:
    """Interrogate one repo into a normalized snapshot.

    Returns ``None`` only when the repo is unreadable (404/403) or when it is unchanged
    *and* there is no prior snapshot to carry forward. A primary-resource ``304`` reuses
    the repo-body-derived checks from ``previous`` and re-fetches all volatile signals.
    """
    from hangar.providers.github.adapter import _FORBIDDEN, _NOT_FOUND, _NOT_MODIFIED

    owner = connection.owner
    granted = connection.granted_capabilities
    cget = adapter._conditional_get

    repo_data = await cget(gh, connection.id, f"/repos/{owner}/{repo_ref}", conditional=True)
    if repo_data is _NOT_FOUND or repo_data is _FORBIDDEN:
        return None  # repo unreadable on this connection — keep any cached snapshot
    if repo_data is _NOT_MODIFIED:
        carried = previous if _carries_body_checks(previous) else None
        if carried is None:
            # A 304 with no cached snapshot to carry forward — e.g. a stale in-memory ETag
            # that outlived the row after the repo was pruned from an allowlist and
            # re-added. The 304 can't be acted on, so refetch the repo in full to rebuild
            # rather than reporting it permanently absent until its body next changes.
            # Likewise a snapshot that never recorded evaluating the body-derived checks (one
            # stored before #204, e.g. by v0.3.11): carrying its fails forward and calling the
            # rest evaluated would be a pass by omission (Constitution VIII).
            repo_data = await cget(
                gh, connection.id, f"/repos/{owner}/{repo_ref}", conditional=False
            )
            if not isinstance(repo_data, dict):
                return None
            meta_fails, meta_unknowns, description, default_branch, license_spdx = _metadata_checks(
                repo_data
            )
        else:
            meta_fails, meta_unknowns, description, default_branch, license_spdx = (
                _metadata_from_previous(carried)
            )
    else:
        meta_fails, meta_unknowns, description, default_branch, license_spdx = _metadata_checks(
            repo_data
        )
    # Whether the repo is public and not a fork, from the body just read or — on a 304, which
    # says that body is unchanged — from the one remembered at the last full read (#110).
    visibility_key = (connection.id, repo_ref)
    if isinstance(repo_data, dict):
        public_source = _public_source(repo_data)
        if public_source is None:
            adapter._repo_public_source.pop(visibility_key, None)
        else:
            adapter._repo_public_source[visibility_key] = public_source
    else:
        public_source = adapter._repo_public_source.get(visibility_key)
    # The ``public`` fact (catalog v3), decided before the volatile reads: a read that
    # exists only on public repositories is skipped where the body says the repo is not.
    public_fact = _public_fact(repo_data, previous)

    # The default-branch head commit, read first: every file read below is pinned to it, so
    # the snapshot's file and content checks are exactly those of ``observed_revision``
    # (#222), and its tree answers every file-presence question in one read (#226).
    head = await _read_head(adapter, gh, connection.id, owner, repo_ref, default_branch)
    files = _Files(adapter, gh, connection.id, owner, repo_ref, head)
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
        alerts,
        release_pending,
        pulls,
        pr_marks,
    ) = await _dynamic_checks(
        adapter,
        gh,
        connection,
        owner,
        repo_ref,
        default_branch,
        granted,
        files,
        head,
        public_source,
        signals,
        details,
        public_fact,
    )

    # The repo's committed .hangar.json opt-outs. Gated on file reads; unreadable → {}.
    suppressions: dict[str, str] = {}
    if Capability.read_files in granted:
        suppressions = await _read_suppressions(files)

    fails = meta_fails + dyn_fails
    unknowns = {**meta_unknowns, **dyn_unknowns}
    # Every check a group above actually evaluated this poll (the metadata checks are always
    # evaluated — freshly, or carried forward from the snapshot a 304 revalidated). A catalog
    # check outside this set is `unknown`/`not_evaluated`, never a pass by omission (#204).
    evaluated = set(_METADATA_CHECKS) | dyn_evaluated

    # readme_badges (catalog v2, #263) cross-checks the README's badges against this same
    # interrogation's findings, so it runs last. The README is read from the head commit's
    # tree and blob cache (#226): an unchanged README costs no request.
    outcome, reason, detail = await readme_badges.detect(
        files,
        can_files=Capability.read_files in granted,
        fails=set(fails),
        unknowns=set(unknowns),
        evaluated=evaluated,
        license_spdx=license_spdx,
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
        alerts=alerts,
        release_pending_days=release_pending,
        fails=sorted(set(fails)),
        unknowns=sorted(set(unknowns) - set(fails)),
        evaluated=sorted(evaluated),
        unknown_reasons={k: v for k, v in unknowns.items() if k not in fails},
        suppressions=suppressions,
        license_spdx=license_spdx,
        pull_requests=[PullRequestSummary(**d) for d in pulls],
        pr_marks=pr_marks,
        provider_repo_id=(
            str(repo_data["id"])
            if isinstance(repo_data, dict) and repo_data.get("id") is not None
            else (previous.provider_repo_id if previous is not None else None)
        ),
        observed_revision=head.sha,
        check_details=details,
        traits=_traits(
            signals,
            files,
            can_files=Capability.read_files in granted,
            revision=head.sha,
            owner=owner,
            repo_data=repo_data,
            previous=previous,
            public_fact=public_fact,
        ),
    )


@dataclass(slots=True)
class _FactSignals:
    """What the detector groups observed that a repository fact rests on (spec 018), filled
    as they run so deriving the facts needs no read of its own."""

    dockerfile: str = "unknown"  # present | absent | unknown
    release: str = "unread"  # present | absent | forbidden | unread


def _owner_kind(repo_data: Any) -> str | None:
    owner_type = (repo_data.get("owner") or {}).get("type") if isinstance(repo_data, dict) else None
    if owner_type == "Organization":
        return "organization"
    if owner_type == "User":
        return "user"
    return None


def _traits(
    signals: _FactSignals,
    files: _Files,
    *,
    can_files: bool,
    revision: str | None,
    owner: str,
    repo_data: Any,
    previous: Repo | None,
    public_fact: TraitObservation | None = None,
) -> dict[RepoTrait, TraitObservation]:
    """The repository facts, from reads this interrogation already made (spec 018)."""
    if isinstance(repo_data, dict):
        org = facts.org_owned(_owner_kind(repo_data), owner)
    elif previous is not None and previous.traits and RepoTrait.org_owned in previous.traits:
        # A 304: the repository body is unchanged, so is what it said about the owner.
        org = previous.traits[RepoTrait.org_owned]
    else:
        org = facts.org_owned(None, owner)
    public = public_fact if public_fact is not None else _public_fact(repo_data, previous)
    if can_files:
        docker = facts.dockerfile(signals.dockerfile, revision)
        workflows = facts.workflows(files.workflows_state, revision, _WORKFLOW_DIR)
        manifest = facts.package_manifest(
            {p: files.known_presence(p) for p in facts.MANIFEST_PATHS}, revision
        )
    else:
        docker = facts.dockerfile("no_grant", revision)
        workflows = facts.workflows("no_grant", revision, _WORKFLOW_DIR)
        manifest = facts.package_manifest({}, revision, no_grant=True)
    return facts.assemble(
        dockerfile_fact=docker,
        workflows_fact=workflows,
        releases_fact=facts.releases(signals.release),
        manifest_fact=manifest,
        org_fact=org,
        public_fact=public,
    )


def _public_fact(repo_data: Any, previous: Repo | None) -> TraitObservation:
    """The ``public`` fact from the repository body just read or — on a 304, which says the
    body is unchanged — the one recorded with the previous snapshot."""
    if isinstance(repo_data, dict):
        return facts.public(_visibility(repo_data))
    if previous is not None and previous.traits and RepoTrait.public in previous.traits:
        return previous.traits[RepoTrait.public]
    return facts.public(None)


def _visibility(repo_data: dict) -> str | None:
    """``public`` / ``private`` / ``internal`` from the repository body: its ``visibility``
    field, else its ``private`` flag; None when it says neither."""
    visibility = repo_data.get("visibility")
    if visibility in ("public", "private", "internal"):
        return str(visibility)
    private = repo_data.get("private")
    if isinstance(private, bool):
        return "private" if private else "public"
    return None


def _license_spdx(repo_data: Any) -> str | None:
    """The SPDX id of a detected license, or None when absent/unidentifiable.

    GitHub reports ``NOASSERTION`` when a LICENSE file exists but maps to no known SPDX id
    (custom/unrecognized) — the license check still passes, but there's no id to show.
    """
    lic = repo_data.get("license") or {}
    spdx = lic.get("spdx_id")
    return spdx if spdx and spdx != "NOASSERTION" else None


def _metadata_checks(
    repo_data: Any,
) -> tuple[list[str], dict[str, UnknownReason], str, str, str | None]:
    """Checks derived from the primary repo resource body (license/description/branch/secret)."""
    fails: list[str] = []
    unknowns: dict[str, UnknownReason] = {}

    if not repo_data.get("license"):
        fails.append("license")
    # The catalog check is "Description & topics set" — both are required; the evidence
    # string (project_meta) reports which is missing without claiming both are empty.
    if not (repo_data.get("description") and repo_data.get("topics")):
        fails.append("description")
    default_branch = repo_data.get("default_branch") or "main"
    if default_branch != "main":
        fails.append("default_branch")

    saa = repo_data.get("security_and_analysis")
    if saa is not None:
        ss = (saa.get("secret_scanning") or {}).get("status")
        pp = (saa.get("secret_scanning_push_protection") or {}).get("status")
        if ss != "enabled" or pp != "enabled":
            fails.append("secret_scanning")
    else:
        # `security_and_analysis` is omitted entirely when the token is not repo-admin
        # (and for some plans/visibilities), so an absent field means the state is
        # unreadable — honestly `unknown`, never a fabricated `fail` (Constitution VIII).
        unknowns["secret_scanning"] = UnknownReason.missing_permission

    return (
        fails,
        unknowns,
        repo_data.get("description") or "",
        default_branch,
        _license_spdx(repo_data),
    )


def _carries_body_checks(previous: Repo | None) -> bool:
    """Whether a 304 can reuse ``previous``'s body-derived checks: only when that snapshot
    recorded evaluating every one of them."""
    return (
        previous is not None
        and previous.evaluated is not None
        and all(c in previous.evaluated for c in _METADATA_CHECKS)
    )


def _metadata_from_previous(
    previous: Repo,
) -> tuple[list[str], dict[str, UnknownReason], str, str, str | None]:
    """Carry the repo-body-derived checks (and their unknown reasons) from a prior snapshot on a 304."""
    fails = [c for c in previous.fails if c in _METADATA_CHECKS]
    unknowns = {
        c: previous.unknown_reasons.get(c, UnknownReason.undeterminable)
        for c in previous.unknowns
        if c in _METADATA_CHECKS
    }
    return fails, unknowns, previous.description, previous.default_branch, previous.license_spdx


async def _dynamic_checks(
    adapter: GitHubAdapter,
    gh: GitHub,
    connection: ProviderConnection,
    owner: str,
    repo_ref: str,
    default_branch: str,
    granted: set[Capability],
    files: _Files,
    head: _Head,
    public_source: bool | None = None,
    signals: _FactSignals | None = None,
    details: dict[str, str] | None = None,
    public_fact: TraitObservation | None = None,
) -> tuple[
    list[str],
    dict[str, UnknownReason],
    set[str],
    int,
    int,
    CIStatus,
    AlertCounts,
    int | None,
    list[dict],
    dict[str, PrMark],
]:
    """All checks that can change without the primary repo resource's ETag changing.

    Always re-evaluated each poll (even on a 304) so security/activity drift surfaces.
    A ``403`` on any resource yields ``unknown`` for the affected check(s) rather than
    propagating an exception that would abort the whole snapshot.
    """
    from hangar.providers.github.adapter import (
        _FORBIDDEN,
        _NO_CONTENT,
        _NOT_FOUND,
        _UNPROCESSABLE,
        _ForbiddenDetail,
    )

    cget = adapter._conditional_get
    cached = adapter._cached_get
    sig = signals if signals is not None else _FactSignals()
    fails: list[str] = []
    unknowns: dict[str, UnknownReason] = {}
    # Check ids each group evaluates, recorded when the group runs (#204).
    evaluated: set[str] = set()

    def _unknown(reason: UnknownReason, *check_ids: str) -> None:
        for cid in check_ids:
            unknowns[cid] = reason

    can_files = Capability.read_files in granted
    can_settings = Capability.read_settings in granted
    can_alerts = Capability.read_alerts in granted
    can_org = Capability.read_org_policy in granted

    # Scalars produced by the activity groups below (filled via nonlocal).
    open_prs = bot_prs = 0
    pull_details: list[dict] = []
    pr_marks: dict[str, PrMark] = {}
    ci = CIStatus.none
    no_runs = False  # the runs read answered, and listed no run on the default branch
    alerts = AlertCounts()
    release_pending: int | None = None
    # Signals for checks whose outcome combines a workflow read with a file/release read
    # (sbom, signed_releases). Set by the groups; combined once, race-free, after the gather.
    sbom_wf = signing_wf = sbom_file = release_signed = False
    # Reads that could not be made (spec 018 review): a check that inspects them has no evidence
    # either way, so it is unknown — never a pass by vacuity, never a fail for what went unread.
    workflows_unread = False
    release_unread: UnknownReason | None = None

    async def _present(path: str) -> bool:
        return await files.exists(path) == "present"

    # The groups below are independent provider reads with no cross-dependency, so they run
    # concurrently (asyncio.gather) instead of serially — the bulk of a repo's poll latency.
    # Each appends to the shared fails/unknowns (list.append is atomic between awaits and the
    # caller normalizes order) and writes its scalar via nonlocal. The conditional reads each
    # remember their own (connection, path, params) entry, so concurrency is safe.

    async def _files_group() -> None:
        # file-presence checks (head-commit tree, #226; a direct read that 403s = unknown) + cooldown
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
                if state != "absent":  # "present", or "unknown" (403 on the read)
                    return check_id, state
            return check_id, "absent"

        statuses = dict(await asyncio.gather(*(_one(c, p) for c, p in _FILE_CHECKS.items())))
        for cid, st in statuses.items():
            if st == "unknown":  # 403 on a direct read the tree could not answer
                _unknown(UnknownReason.missing_permission, cid)
            elif st == "absent":
                fails.append(cid)

        # cooldown: the present update-bot config must declare a cooldown (requires reading
        # content). Dependabot uses a `cooldown:` block; Renovate uses `minimumReleaseAge`
        # (legacy `stabilityDays`). Keyed off dependabot_updates so a repo with no update bot
        # at all fails once (here) rather than twice.
        if statuses.get("dependabot_updates") == "unknown":
            _unknown(UnknownReason.missing_permission, "cooldown")
        elif statuses.get("dependabot_updates") == "absent":
            fails.append("cooldown")  # no update bot configured at all
        elif not await _has_cooldown(files):
            fails.append("cooldown")

        # pinned_deps: a committed Dockerfile must pin its base image(s) by @sha256 digest.
        # The same read records whether there is a Dockerfile at all: the check's
        # applicability rests on it (spec 018), so a repo without one is not applicable, never
        # a pass by vacuity.
        sig.dockerfile, docker = await files.read_text_state(_DOCKERFILE)
        if sig.dockerfile == "unknown":
            # Whether there is a Dockerfile could not be read: nothing was inspected, so no
            # result — even when an operator override says the check applies.
            _unknown(UnknownReason.missing_permission, "pinned_deps")
        elif sig.dockerfile == "present" and docker is None:
            _unknown(UnknownReason.undeterminable, "pinned_deps")  # there, but unreadable
        elif docker is not None and dockerfile_has_unpinned_base(docker):
            fails.append("pinned_deps")

        # sbom: a committed SBOM file satisfies half of the check (workflow marker is the other).
        for cand in _SBOM_FILE_CANDIDATES:
            if await _present(cand):
                sbom_file = True
                break

    async def _settings_group() -> None:
        # settings/ruleset checks (403 = unknown, 404 = not configured = fail)
        evaluated.update(
            ["branch_protection", "workflow_permissions", "code_scanning", "signed_commits"]
        )
        if not can_settings:
            _unknown(
                UnknownReason.missing_permission,
                "branch_protection",
                "workflow_permissions",
                "code_scanning",
                "signed_commits",
            )
            return
        # Conditional reads (#226): each keeps only the fields decided on below, so a 304
        # answers from memory with the same value a full read would give.
        prot, wf_perms, cs = await asyncio.gather(
            cached(
                gh,
                connection.id,
                f"/repos/{owner}/{repo_ref}/branches/{default_branch}/protection",
                project=_project_protection,
            ),
            cached(
                gh,
                connection.id,
                f"/repos/{owner}/{repo_ref}/actions/permissions/workflow",
                project=_project_keys("default_workflow_permissions"),
            ),
            cached(
                gh,
                connection.id,
                f"/repos/{owner}/{repo_ref}/code-scanning/analyses",
                project=_project_exists,
            ),
        )
        # signed_commits (#226): the protection body GitHub returns carries
        # ``required_signatures.enabled`` — the very value the dedicated endpoint answers — so
        # a protected branch whose body states it costs no second read. An unprotected branch
        # (protection 404) cannot require signatures: the dedicated endpoint 404s too, which
        # was always a fail. Anything else (403, a body without the field, an unexpected
        # answer) reads the dedicated endpoint as before; there a 403 → unknown.
        signed = prot.get("required_signatures") if isinstance(prot, dict) else None
        if isinstance(signed, bool):
            if not signed:
                fails.append("signed_commits")
        elif prot is _NOT_FOUND:
            fails.append("signed_commits")
        else:
            sigs = await cached(
                gh,
                connection.id,
                f"/repos/{owner}/{repo_ref}/branches/{default_branch}/protection/required_signatures",
                project=_project_keys("enabled"),
            )
            if sigs is _FORBIDDEN:
                _unknown(UnknownReason.missing_permission, "signed_commits")
            elif isinstance(sigs, dict):
                if not sigs.get("enabled"):
                    fails.append("signed_commits")
            else:
                fails.append("signed_commits")
        if prot is _FORBIDDEN:
            _unknown(UnknownReason.missing_permission, "branch_protection")
        elif prot is _NOT_FOUND:
            fails.append("branch_protection")
        if isinstance(wf_perms, dict):
            if wf_perms.get("default_workflow_permissions") != "read":
                fails.append("workflow_permissions")
        elif wf_perms is _FORBIDDEN:
            _unknown(UnknownReason.missing_permission, "workflow_permissions")
        elif wf_perms is _NOT_FOUND:
            fails.append("workflow_permissions")
        if cs is _FORBIDDEN:
            _unknown(UnknownReason.missing_permission, "code_scanning")
        elif cs is _NOT_FOUND:
            fails.append("code_scanning")

    async def _org_group() -> None:
        # org 2FA enforcement (org policy scope)
        evaluated.add("two_fa")
        if not can_org:
            _unknown(UnknownReason.missing_permission, "two_fa")
            return
        org = await cached(
            gh,
            connection.id,
            f"/orgs/{owner}",
            project=_project_keys("two_factor_requirement_enabled"),
        )
        if isinstance(org, dict):
            # GitHub only reveals `two_factor_requirement_enabled` to org owners; an absent or
            # null field is unreadable, not "not enforced" — never a fabricated fail.
            enforced = org.get("two_factor_requirement_enabled")
            if enforced is None:
                _unknown(UnknownReason.missing_permission, "two_fa")
            elif not enforced:
                fails.append("two_fa")
        elif org is _NOT_FOUND:
            # The owner is a user account, not an org: there is no org 2FA policy to read.
            _unknown(UnknownReason.unavailable, "two_fa")
        elif org is _FORBIDDEN:
            _unknown(UnknownReason.missing_permission, "two_fa")
        else:
            _unknown(UnknownReason.undeterminable, "two_fa")

    async def _workflows_group() -> None:
        # Everything derived from parsing .github/workflows/*: dep_review / conventional /
        # actions_pinned_sha / dangerous_workflow / ci_tests_on_pr, plus the workflow-side
        # signals for sbom and signed_releases.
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
            # The workflow directory could not be listed: the workflow-derived checks have
            # nothing to read (a refused listing is not "no workflows"). conventional can still
            # pass on a commitlint config file.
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
                if await _present(p):  # short-circuits on the first config that exists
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
        # release_health: age of unreleased commits = default-branch HEAD date − last release.
        # signed_releases (workflow-independent side): the latest release's signature assets.
        nonlocal release_pending, release_signed, release_unread
        evaluated.add("release_health")
        rel = await cached(
            gh,
            connection.id,
            f"/repos/{owner}/{repo_ref}/releases/latest",
            project=_project_release,
        )
        if isinstance(rel, dict):
            release_signed = release_assets_signed(rel.get("assets") or [])
            sig.release = "present"
        elif rel is _NOT_FOUND:
            sig.release = "absent"
        elif rel is _FORBIDDEN:
            sig.release = "forbidden"
            release_unread = UnknownReason.missing_permission
        else:
            release_unread = UnknownReason.undeterminable
        if release_unread is not None:
            # The latest release could not be read: there is no baseline to measure from, and
            # "no answer" is not "no unreleased commits".
            _unknown(release_unread, "release_health")
            return
        if isinstance(rel, dict) and (
            _parse_dt(rel.get("published_at")) is None or head.committed_at is None
        ):
            _unknown(UnknownReason.undeterminable, "release_health")  # one side has no date
            return
        release_pending = _release_pending_days(rel, head.committed_at)
        if release_pending is not None and release_pending >= _RELEASE_STALE_DAYS:
            fails.append("release_health")

    async def _tree_group() -> None:
        # binary_artifacts: recursive git-tree scan for committed executables/compiled output,
        # from the same default-branch tree read the file checks use (read once, #226).
        evaluated.add("binary_artifacts")
        if not can_files:
            _unknown(UnknownReason.missing_permission, "binary_artifacts")
            return
        index = files.index
        if index is not None:
            if index.has_binaries:
                fails.append("binary_artifacts")
            elif index.truncated:
                # GitHub caps a tree at ~100k entries; a truncated listing we didn't find a
                # binary in is not a clean pass — report it honestly as unknown.
                _unknown(UnknownReason.undeterminable, "binary_artifacts")
        elif files.tree_forbidden:
            _unknown(UnknownReason.missing_permission, "binary_artifacts")
        else:  # 404/other → undeterminable, honestly unknown (never a fabricated pass)
            _unknown(UnknownReason.undeterminable, "binary_artifacts")

    async def _pulls_group() -> None:
        nonlocal open_prs, bot_prs, pull_details, pr_marks
        open_prs, bot_prs, pull_details, pr_marks = await _pull_data(
            cached, gh, connection.id, owner, repo_ref
        )

    async def _ci_group() -> None:
        nonlocal ci, no_runs
        evaluated.add("ci_workflow_green")
        ci, no_runs = await _ci_status(cached, gh, connection.id, owner, repo_ref, default_branch)
        if ci is CIStatus.fail:
            fails.append("ci_workflow_green")
        # No run to judge is decided after the gather, against the workflow listing (#275).

    async def _alerts_group() -> None:
        nonlocal alerts
        if can_alerts:
            alerts = await _alert_counts(adapter, gh, connection.id, owner, repo_ref)

    async def _dependabot_alerts_group() -> None:
        # vulnerability-alerts endpoint: 204 (enabled), 404 (disabled), 403 (unreadable).
        # Capability-gated on read_alerts so an undeterminable state is honestly `unknown`.
        evaluated.add("dependabot_alerts")
        if not can_alerts:
            _unknown(UnknownReason.missing_permission, "dependabot_alerts")
            return
        va = await cget(gh, connection.id, f"/repos/{owner}/{repo_ref}/vulnerability-alerts")
        if va is _NOT_FOUND:
            fails.append("dependabot_alerts")  # endpoint 404 → alerts disabled
        elif va is _FORBIDDEN:
            _unknown(UnknownReason.missing_permission, "dependabot_alerts")
        elif va is not _NO_CONTENT:  # any unexpected body → cannot determine
            _unknown(UnknownReason.undeterminable, "dependabot_alerts")
        # _NO_CONTENT (204) → alerts enabled → passing (no entry)

    async def _private_vulnerability_reporting_group() -> None:
        # 200 {"enabled": bool}: true → pass, false → fail. The read needs only repository
        # metadata, so it is not gated on the settings grant. A refusal (403) → unknown
        # (missing_permission). GitHub documents 422 as this endpoint's error (as on a
        # repository where the feature does not exist); a 400/410/422 is the feature's
        # absence → unknown (unavailable), never a failed sync. A 404 or any other answer →
        # unknown (undeterminable), never a guess. The feature exists only on public
        # repositories, so where the body says the repository is not public nothing is read:
        # the check is not applicable there (an applies override cannot make it apply).
        evaluated.add("private_vulnerability_reporting")
        if public_fact is not None and public_fact.value is False:
            _unknown(UnknownReason.unavailable, "private_vulnerability_reporting")
            return
        pvr = await cached(
            gh,
            connection.id,
            f"/repos/{owner}/{repo_ref}/private-vulnerability-reporting",
            project=_project_keys("enabled"),
            unprocessable_ok=True,
        )
        if isinstance(pvr, dict) and isinstance(pvr.get("enabled"), bool):
            if not pvr["enabled"]:
                fails.append("private_vulnerability_reporting")
        elif pvr is _FORBIDDEN:
            _unknown(UnknownReason.missing_permission, "private_vulnerability_reporting")
        elif pvr is _UNPROCESSABLE:
            _unknown(UnknownReason.unavailable, "private_vulnerability_reporting")
        else:
            _unknown(UnknownReason.undeterminable, "private_vulnerability_reporting")

    async def _security_updates_group() -> None:
        # automated-security-fixes returns 200 {"enabled": bool, "paused": bool}. A *paused*
        # config is not raising fix PRs either, so it fails alongside an outright-disabled
        # one. 404 means the repo cannot have them (dependency graph/alerts off) → fail;
        # 403 or an unexpected body → honestly `unknown` rather than a guessed pass/fail.
        # Gated on read_alerts to mirror the sibling `dependabot_alerts` toggle read.
        evaluated.add("dependabot_security_updates")
        if not can_alerts:
            _unknown(UnknownReason.missing_permission, "dependabot_security_updates")
            return
        asf = await cached(
            gh,
            connection.id,
            f"/repos/{owner}/{repo_ref}/automated-security-fixes",
            project=_project_keys("enabled", "paused"),
        )
        if asf is _NOT_FOUND:
            fails.append("dependabot_security_updates")
        elif isinstance(asf, dict):
            if not asf.get("enabled") or asf.get("paused"):
                fails.append("dependabot_security_updates")
        elif asf is _FORBIDDEN:
            _unknown(UnknownReason.missing_permission, "dependabot_security_updates")
        else:
            _unknown(UnknownReason.undeterminable, "dependabot_security_updates")

    async def _dependency_graph_group() -> None:
        # #110: the dependency-review compare endpoint is the call the dependency-review
        # action itself makes, and it only answers when the dependency graph is on. Comparing
        # the head commit with itself asks for the smallest possible diff: 200 with a JSON
        # list → the graph is enabled → pass.
        #
        # A 403 is NOT read as "off" by itself. GitHub documents it for a private repository
        # without GitHub Advanced Security and for a fork, and a refused grant is a 403 too.
        # It is a fail only when BOTH hold: GitHub's own message names the dependency graph
        # / dependency review (not a permission refusal), and the repo is public and not a
        # fork, where neither documented alternative applies. Anything else is `unknown` —
        # never a guessed fail for a private repo whose graph may well be on.
        evaluated.add("dependency_graph")
        if not can_files:
            _unknown(UnknownReason.missing_permission, "dependency_graph")
            return
        if head.sha is None:  # empty / unreadable default branch: nothing to compare
            _unknown(UnknownReason.undeterminable, "dependency_graph")
            return
        diff = await cached(
            gh,
            connection.id,
            f"/repos/{owner}/{repo_ref}/dependency-graph/compare/{head.sha}...{head.sha}",
            project=_project_diff,
            forbidden_detail=True,
        )
        if isinstance(diff, list):
            return  # the graph answered → enabled → passing (no entry)
        if isinstance(diff, _ForbiddenDetail):
            if not _names_dependency_graph(diff.message):
                _unknown(UnknownReason.missing_permission, "dependency_graph")
            elif public_source is True:
                fails.append("dependency_graph")
            else:  # private, a fork, or visibility unknown: the 403 cannot be attributed
                _unknown(UnknownReason.undeterminable, "dependency_graph")
            return
        # 404 (commit/repo not resolvable) or an unexpected body → cannot determine.
        _unknown(UnknownReason.undeterminable, "dependency_graph")

    await asyncio.gather(
        _files_group(),
        _settings_group(),
        _org_group(),
        _workflows_group(),
        _release_group(),
        _tree_group(),
        _pulls_group(),
        _ci_group(),
        _alerts_group(),
        _dependabot_alerts_group(),
        _security_updates_group(),
        _dependency_graph_group(),
        _private_vulnerability_reporting_group(),
    )

    # Combine the multi-read checks once, after the gather (race-free): sbom passes on a
    # committed SBOM file OR an SBOM-generating workflow; signed_releases passes on signing
    # tooling in a workflow OR signature assets on the latest release. Both depend on file
    # reads, so they are honestly `unknown` when the file capability is absent.
    evaluated.update(["sbom", "signed_releases"])
    if can_files:
        if sbom_file or sbom_wf:
            pass
        elif workflows_unread:
            _unknown(UnknownReason.undeterminable, "sbom")
        else:
            fails.append("sbom")
    else:
        _unknown(UnknownReason.missing_permission, "sbom")
    if signing_wf or release_signed:
        pass
    elif not can_files:
        _unknown(UnknownReason.missing_permission, "signed_releases")
    elif workflows_unread:
        _unknown(UnknownReason.undeterminable, "signed_releases")
    elif release_unread is not None:
        _unknown(release_unread, "signed_releases")  # its signature assets went unread
    else:
        fails.append("signed_releases")

    # ci_workflow_green with no run to judge (#275): a repository whose workflow directory was
    # read and holds no workflow has no CI configured — the catalog counts that as a fail. Only
    # when both reads answered: an unreadable listing or runs read, a run still in progress, or
    # workflows that have not run yet leave it honestly unknown (never a fail for what went
    # unread). Both reads were already made; this costs no request.
    if ci is CIStatus.none:
        if no_runs and files.workflows_state == "absent":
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
        alerts,
        release_pending,
        pull_details,
        pr_marks,
    )


@dataclass(frozen=True, slots=True)
class _Head:
    """The default-branch head commit as read (#222). ``sha`` is None when it could not be
    read: ``status`` says why (``ok`` | ``empty`` (409) | ``not_found`` | ``forbidden`` |
    ``undeterminable``)."""

    sha: str | None
    committed_at: datetime | None
    status: str


async def _read_head(
    adapter: GitHubAdapter, gh: GitHub, cid: str, owner: str, repo: str, branch: str
) -> _Head:
    """Read the default-branch head commit (conditional: a 304 answers from memory)."""
    from hangar.providers.github.adapter import _EMPTY, _FORBIDDEN, _NOT_FOUND

    data = await adapter._cached_get(
        gh,
        cid,
        f"/repos/{owner}/{repo}/commits/{branch}",
        project=_project_head,
        empty_ok=True,
    )
    if isinstance(data, dict):
        sha = object_id(data.get("sha"))
        # The committer date is a fact of the read even when the body carries no usable SHA
        # (then no revision is claimed and the files are probed unpinned).
        return _Head(sha, _parse_dt(data.get("date")), "ok" if sha else "undeterminable")
    if data is _EMPTY:
        return _Head(None, None, "empty")
    if data is _NOT_FOUND:
        return _Head(None, None, "not_found")
    if data is _FORBIDDEN:
        return _Head(None, None, "forbidden")
    return _Head(None, None, "undeterminable")


class _Files:
    """File reads for one interrogation, answered from the head commit's tree (#226).

    Presence comes from one recursive tree read (``load_tree``); a path the tree cannot
    answer (it was not read, or it was truncated before the path) is probed through the
    contents API, pinned to the head commit when one was read. File text comes from the blob
    the tree names (immutable, so remembered by SHA) or, for a symlink or an unindexed path,
    from the pinned contents API.
    """

    def __init__(
        self, adapter: GitHubAdapter, gh: GitHub, cid: str, owner: str, repo: str, head: _Head
    ) -> None:
        self._adapter = adapter
        self._gh = gh
        self._cid = cid
        self._owner = owner
        self._repo = repo
        self._head = head
        self.index: TreeIndex | None = None
        self.tree_forbidden = False
        self._root_lock = asyncio.Lock()
        self._root_read = False
        self._root: str | None = None
        # The root directory's entry names when the root listing was read and listed them.
        self._root_names: frozenset[str] | None = None
        # Whether the workflow directory holds a workflow file, as ``workflow_texts`` read it:
        # present | absent | unknown (spec 018).
        self.workflows_state = "unknown"

    @property
    def _ref(self) -> dict[str, str] | None:
        return {"ref": self._head.sha} if self._head.sha else None

    async def _without_tree(self) -> str | None:
        """With no tree to answer from, one root-directory read settles every direct read
        that would follow (#226): ``absent`` | ``forbidden`` | None (read each path).

        GitHub grants contents access per repository, never per path, and every path lives
        under the root: a 404 on the root directory at this ref (an empty repository or a
        missing branch) or an empty root listing means each path read would 404 too, and a
        403 means each would 403. So the outcome is the one the per-path reads give — at one
        request instead of ~50. A non-empty root listing settles nothing: read each path.
        """
        from hangar.providers.github.adapter import _FORBIDDEN, _NOT_FOUND

        async with self._root_lock:
            if not self._root_read:
                root = await self._adapter._conditional_get(
                    self._gh, self._cid, f"/repos/{self._owner}/{self._repo}/contents", self._ref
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
        """Whether ``path`` exists as far as reads ALREADY made settle it — never a probe.

        The tree index answers when it can; with no tree, a root listing that was read settles
        a root path (an empty or missing root settles every path). Otherwise None: not known.
        """
        if self.index is not None:
            return self.index.lookup(path)
        if not self._root_read or self._root == "forbidden":
            return None
        if self._root == "absent":
            return False
        if self._root_names is not None and "/" not in path:
            return path in self._root_names
        return None

    async def load_tree(self) -> None:
        """Index the head commit's tree (once per commit SHA, remembered per connection)."""
        from hangar.providers.github.adapter import _FORBIDDEN

        head = self._head
        if head.status == "empty":
            # 409 "Git Repository is empty": there is no commit, so there are no files.
            self.index = TreeIndex()
            return
        if head.sha is None:
            # No head commit to read a tree of. A 403 on it is a permission gap; anything
            # else (404, an unexpected body) leaves every path to the direct probes.
            self.tree_forbidden = head.status == "forbidden"
            return
        key = (self._cid, self._repo)
        hit = self._adapter.trees.get(key)
        if hit is not None and hit[0] == head.sha:
            self.index = hit[1]
            return
        tree = await self._adapter._conditional_get(
            self._gh,
            self._cid,
            f"/repos/{self._owner}/{self._repo}/git/trees/{head.sha}",
            {"recursive": "1"},
            empty_ok=True,
        )
        if isinstance(tree, dict) and isinstance(tree.get("tree"), list):
            self.index = build_tree_index(
                tree["tree"],
                truncated=bool(tree.get("truncated")),
                paths=_TREE_PATHS,
                workflow_dirs=(_WORKFLOW_DIR,),
                binary_extensions=_BINARY_EXTENSIONS,
            )
            self._adapter.trees.put(key, (head.sha, self.index))
        elif tree is _FORBIDDEN:
            self.tree_forbidden = True

    async def _probe(self, path: str) -> object:
        return await self._adapter._conditional_get(
            self._gh,
            self._cid,
            f"/repos/{self._owner}/{self._repo}/contents/{path}",
            self._ref,
        )

    async def exists(self, path: str) -> str:
        """``present`` | ``absent`` | ``unknown`` (a 403 on the direct read)."""
        from hangar.providers.github.adapter import _FORBIDDEN, _NOT_FOUND

        if self.index is not None:
            known = self.index.lookup(path)
            if known is not None:
                return "present" if known else "absent"
        elif (settled := await self._without_tree()) is not None:
            return "absent" if settled == "absent" else "unknown"
        r = await self._probe(path)
        if r is _FORBIDDEN:
            return "unknown"
        return "absent" if r is _NOT_FOUND else "present"

    async def read_text(self, path: str) -> str | None:
        """The file's text, or None when absent, unreadable, a directory or not text."""
        return (await self.read_text_state(path))[1]

    async def read_text_state(self, path: str) -> tuple[str, str | None]:
        """``read_text`` plus whether the file is there: (``present`` | ``absent`` |
        ``unknown``, text). The same reads as ``read_text``, so knowing the state costs nothing
        (spec 018); ``unknown`` = the read was refused or gave no usable answer."""
        if self.index is not None:
            known = self.index.lookup(path)
            if known is False:
                return "absent", None
            if known:
                entry = self.index.entries[path]
                if entry.type == "tree":
                    return "absent", None  # a directory is not the file (no text either)
                if entry.is_regular_file:
                    return "present", await self._blob_text(entry.sha)
        elif (settled := await self._without_tree()) is not None:
            # every path is absent, or every read is forbidden
            return ("absent" if settled == "absent" else "unknown"), None
        return await _read_text_state(
            self._adapter._conditional_get,
            self._gh,
            self._cid,
            self._owner,
            self._repo,
            path,
            self._ref,
        )

    async def _blob_text(self, sha: str) -> str | None:
        """A blob's decoded text, remembered by (connection, blob SHA): a blob never changes."""
        sha_id = object_id(sha)
        if sha_id is None:
            return None
        key = (self._cid, sha_id)
        hit = self._adapter.blobs.get(key)
        if hit is not None:
            return hit[0]
        data = await self._adapter._conditional_get(
            self._gh, self._cid, f"/repos/{self._owner}/{self._repo}/git/blobs/{sha_id}"
        )
        if not isinstance(data, dict):
            return None  # 404/403: unreadable now, not remembered
        text = _decode(data)
        if text is None or len(text) <= _BLOB_TEXT_CACHE_MAX_CHARS:
            self._adapter.blobs.put(key, (text,))
        return text

    async def workflow_texts(self) -> list[str]:
        """The text of every ``.github/workflows/*.yml`` file (comments intact).

        From the tree when it is complete; otherwise (no tree, or a truncated one that may
        have cut the directory short) from the directory listing, pinned to the head commit.
        Returns [] when there is no workflows directory.
        """
        from hangar.providers.github.adapter import _NOT_FOUND

        if self.index is not None and not self.index.truncated:
            self.workflows_state = "present" if self.index.workflows else "absent"
            texts = [await self._blob_text(entry.sha) for _path, entry in self.index.workflows]
            return [t for t in texts if t]
        if self.index is None and (settled := await self._without_tree()) is not None:
            self.workflows_state = "absent" if settled == "absent" else "unknown"
            return []  # no workflows directory, or none readable
        listing = await self._adapter._conditional_get(
            self._gh,
            self._cid,
            f"/repos/{self._owner}/{self._repo}/contents/{_WORKFLOW_DIR}",
            self._ref,
        )
        if not isinstance(listing, list):
            self.workflows_state = "absent" if listing is _NOT_FOUND else "unknown"
            return []
        self.workflows_state = (
            "present"
            if any(
                item.get("type") == "file" and str(item.get("name", "")).endswith((".yml", ".yaml"))
                for item in listing
            )
            else "absent"
        )
        out: list[str] = []
        for item in listing:
            name = item.get("name", "")
            if item.get("type") != "file" or not name.endswith((".yml", ".yaml")):
                continue
            text = await _read_text(
                self._adapter._conditional_get,
                self._gh,
                self._cid,
                self._owner,
                self._repo,
                item["path"],
                self._ref,
            )
            if text:
                out.append(text)
        return out


# Files longer than this are decoded but not remembered (workflow and config files are small).
_BLOB_TEXT_CACHE_MAX_CHARS = 256 * 1024


# Projections for the conditional reads (#226): only the fields detection decides on are
# remembered, so a 304 answers with exactly the value a full read would produce.
def _project_exists(body: Any) -> dict:
    """The body only matters for being there (a 200, not a 404/403)."""
    return {}


def _project_protection(body: Any) -> dict:
    """Branch protection: only whether it exists (a 200) and, when the body states it,
    whether it requires signed commits (``required_signatures.enabled``, a bool) — so the
    signed-commits check needs no second read (#226). None = the body does not say."""
    signed = (body.get("required_signatures") if isinstance(body, dict) else None) or {}
    enabled = signed.get("enabled") if isinstance(signed, dict) else None
    return {"required_signatures": enabled if isinstance(enabled, bool) else None}


def _project_keys(*keys: str) -> Any:
    def project(body: Any) -> Any:
        if not isinstance(body, dict):
            return body
        return {k: body.get(k) for k in keys if k in body}

    return project


def _project_diff(body: Any) -> Any:
    """A dependency diff only matters for being a list (the graph answered), not for what
    it lists, so a revalidated (304) read is answered without remembering the packages."""
    return [] if isinstance(body, list) else body


# GitHub's refusal when dependency review cannot run names the feature ("Dependency review is
# not supported on this repository. Please ensure that Dependency graph is enabled ..."); a
# permission refusal ("Resource not accessible by integration") does not.
_DEPENDENCY_GRAPH_REFUSAL = re.compile(r"dependency[ -]?(graph|review)", re.IGNORECASE)


def _names_dependency_graph(message: str) -> bool:
    return bool(_DEPENDENCY_GRAPH_REFUSAL.search(message))


def _public_source(repo_data: Any) -> bool | None:
    """True when the repo body says public and not a fork; None when it does not say."""
    private, fork = repo_data.get("private"), repo_data.get("fork")
    if not isinstance(private, bool) or not isinstance(fork, bool):
        return None
    return not private and not fork


def _project_head(body: Any) -> Any:
    if not isinstance(body, dict):
        return body
    committer = (body.get("commit") or {}).get("committer") or {}
    return {"sha": body.get("sha"), "date": committer.get("date")}


def _project_release(body: Any) -> Any:
    if not isinstance(body, dict):
        return body
    return {
        "published_at": body.get("published_at"),
        "assets": [
            {"name": a.get("name")} for a in (body.get("assets") or []) if isinstance(a, dict)
        ],
    }


def _project_runs(body: Any) -> Any:
    if not isinstance(body, dict):
        return body
    runs = body.get("workflow_runs") or []
    return {
        "workflow_runs": [
            {"conclusion": r.get("conclusion")} for r in runs[:1] if isinstance(r, dict)
        ]
    }


def _project_pulls(body: Any) -> Any:
    if not isinstance(body, list):
        return body
    return [
        {
            "number": pr.get("number"),
            "title": pr.get("title"),
            "html_url": pr.get("html_url"),
            "created_at": pr.get("created_at"),
            "updated_at": pr.get("updated_at"),
            "draft": pr.get("draft"),
            "user": {"login": (pr.get("user") or {}).get("login")},
        }
        for pr in body
        if isinstance(pr, dict)
    ]


def _project_alerts(body: Any) -> Any:
    if not isinstance(body, list):
        return body
    return [
        {
            "security_advisory": {"severity": (a.get("security_advisory") or {}).get("severity")},
            "security_vulnerability": {
                "severity": (a.get("security_vulnerability") or {}).get("severity")
            },
        }
        for a in body
        if isinstance(a, dict)
    ]


def _has_unpinned_action(refs: list[str]) -> bool:
    """True if any *external* action ref is not pinned to a 40-hex commit SHA.

    Local (``./…``) and docker (``docker://…``) refs are exempt; reusable workflows and
    marketplace actions (``owner/repo@ref``) must be SHA-pinned (supply-chain hardening).
    """
    for ref in refs:
        if ref.startswith("./") or ref.startswith("docker://") or "/" not in ref:
            continue
        _, _, pinned = ref.partition("@")
        if not _SHA_RE.match(pinned):
            return True
    return False


def _parse_dt(value: object) -> datetime | None:
    from datetime import datetime

    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _release_pending_days(rel: object, head_at: datetime | None) -> int | None:
    """Days of unreleased commits = default-branch HEAD commit date − latest release date.

    None when there is no release (nothing to be behind), the head commit could not be read,
    or HEAD is not ahead of the release. ``rel`` is the ``releases/latest`` body (or a
    sentinel); ``head_at`` the committer date of the head commit the interrogation read.
    """
    if not isinstance(rel, dict):
        return None  # 404 (no releases) → no baseline
    rel_dt = _parse_dt(rel.get("published_at"))
    if rel_dt is None or head_at is None:
        return None
    if head_at <= rel_dt:
        return None  # no unreleased commits
    return (head_at - rel_dt).days


def _decode(data: dict) -> str | None:
    """Decode a contents/blob API body's base64 ``content``."""
    import base64

    if data.get("encoding") == "base64" and data.get("content"):
        try:
            return base64.b64decode(data["content"]).decode("utf-8", "replace")
        except ValueError:
            return None
    return None


async def _read_text(
    cget: Any,
    gh: GitHub,
    cid: str,
    owner: str,
    repo: str,
    path: str,
    ref: dict[str, str] | None = None,
) -> str | None:
    return (await _read_text_state(cget, gh, cid, owner, repo, path, ref))[1]


async def _read_text_state(
    cget: Any,
    gh: GitHub,
    cid: str,
    owner: str,
    repo: str,
    path: str,
    ref: dict[str, str] | None = None,
) -> tuple[str, str | None]:
    """One contents read: (``present`` | ``absent`` | ``unknown``, decoded text or None)."""
    from hangar.providers.github.adapter import _NOT_FOUND

    data = await cget(gh, cid, f"/repos/{owner}/{repo}/contents/{path}", ref)
    if data is _NOT_FOUND:
        return "absent", None
    if isinstance(data, list):
        return "absent", None  # a directory listing: the path is not a file
    if not isinstance(data, dict):
        return "unknown", None  # refused (403), unchanged-without-memory (304) or unusable
    return "present", _decode(data)


async def _read_suppressions(files: _Files) -> dict[str, str]:
    """Read + parse the repo's ``.hangar.json`` into a {check_id: reason} suppression map.

    Fail-safe: an absent file, a 403, or malformed content all yield ``{}`` — never an
    exception. Parsing is contained in ``HangarRepoConfig.parse`` (drops unknown ids).
    """
    raw = await files.read_text(_SUPPRESSIONS_FILE)
    if raw is None:
        return {}
    config = HangarRepoConfig.parse(raw)
    return config.suppressions() if config else {}


async def _has_cooldown(files: _Files) -> bool:
    """Whether the present update-bot config declares a cooldown.

    Dependabot uses a ``cooldown:`` block in dependabot.yml; Renovate uses
    ``minimumReleaseAge`` (legacy ``stabilityDays``) in its config. Reads the Dependabot
    config first, then the Renovate config — a substring check, matching the lightweight
    approach used for the rest of the file-content checks.
    """
    for path in _DEPENDABOT_CONFIG_FILES:
        content = await files.read_text(path)
        if content is not None:
            return "cooldown" in content
    for path in _RENOVATE_CONFIG_FILES:
        content = await files.read_text(path)
        if content is not None:
            return "minimumReleaseAge" in content or "stabilityDays" in content
    return False


_MAX_PAGES = 10  # bound a list resource at ~1000 items rather than silently capping at 100


async def _paged(
    cget: Any, gh: GitHub, cid: str, path: str, params: dict[str, Any], **kw: Any
) -> list:
    """Accumulate a paginated list endpoint so a count isn't silently capped at one page.
    ``kw`` is passed to ``cget`` (e.g. ``project=`` for a conditional reader)."""
    per_page = int(params.get("per_page", 100))
    items: list = []
    for page in range(1, _MAX_PAGES + 1):
        data = await cget(gh, cid, path, {**params, "page": page}, **kw)
        if not isinstance(data, list) or not data:
            break
        items.extend(data)
        if len(data) < per_page:
            break
    return items


_LINK_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


def _next_after_cursor(link_header: str | None) -> str | None:
    """Extract the ``after`` cursor from a ``Link: …; rel="next"`` header, if present."""
    m = _LINK_NEXT_RE.search(link_header or "")
    if not m:
        return None
    from urllib.parse import parse_qs, urlparse

    after = parse_qs(urlparse(m.group(1)).query).get("after")
    return after[0] if after else None


async def _paged_cursor(
    adapter: GitHubAdapter,
    gh: GitHub,
    cid: str,
    path: str,
    params: dict[str, Any],
    project: Any = None,
) -> list:
    """Accumulate a **cursor**-paginated list endpoint (e.g. dependabot alerts).

    Some GitHub list endpoints reject ``?page=`` (400 "Pagination using the page
    parameter is not supported") and instead page via an ``after`` cursor surfaced in the
    ``Link: rel="next"`` header. This follows that cursor (bounded by ``_MAX_PAGES`` like
    ``_paged``) so the count isn't silently capped at one page. A 403/404 (resource
    unreadable/absent) degrades to the items gathered so far rather than aborting; a rate
    limit raises (spec 006 FR-009). Each page is a conditional read (#226).
    """
    from hangar.providers.github.adapter import _Sentinel

    items: list = []
    after: str | None = None
    for _ in range(_MAX_PAGES):
        page_params = {**params, **({"after": after} if after else {})}
        data, link = await adapter.cached_page(gh, cid, path, page_params, project=project)
        if isinstance(data, _Sentinel) or not isinstance(data, list) or not data:
            break
        items.extend(data)
        after = _next_after_cursor(link)
        if not after:
            break
    return items


_PR_DETAIL_CAP = 20  # store the most-recent N open PRs for the activity strip

# Bot-login classification is provider-neutral (Renovate runs on Gitea too) and lives in
# ``hangar.providers.bots``; re-exported here so this module stays the GitHub detection
# façade its callers already import from.
from hangar.providers.bots import is_bot_login, pr_kind, pr_marks_from  # noqa: E402

__all__ = ["interrogate_repo", "is_bot_login", "pr_kind"]


async def _pull_data(
    cget: Any, gh: GitHub, cid: str, owner: str, repo: str
) -> tuple[int, int, list[dict], dict[str, PrMark]]:
    """Open-PR count, dependency-bot count (Dependabot + Renovate), recent PR details, and a
    mark per open PR (number → bot, updated_at) for ordering webhook deliveries (spec 006)."""
    data = await _paged(
        cget,
        gh,
        cid,
        f"/repos/{owner}/{repo}/pulls",
        {"state": "open", "sort": "created", "direction": "desc", "per_page": 100},
        project=_project_pulls,
    )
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
    cget: Any, gh: GitHub, cid: str, owner: str, repo: str, branch: str
) -> tuple[CIStatus, bool]:
    """The latest default-branch Actions run's status, and whether the read answered with no
    run at all (as opposed to being unreadable, or a run that has not concluded)."""
    data = await cget(
        gh,
        cid,
        f"/repos/{owner}/{repo}/actions/runs",
        {"branch": branch, "per_page": 1},
        project=_project_runs,
    )
    if not isinstance(data, dict):
        return CIStatus.none, False
    runs = data.get("workflow_runs")
    if not isinstance(runs, list):
        return CIStatus.none, False  # an unusable body is not "no runs"
    if not runs:
        return CIStatus.none, True
    conclusion = runs[0].get("conclusion")
    if conclusion == "success":
        return CIStatus.passing, False
    if conclusion in ("failure", "timed_out", "cancelled"):
        return CIStatus.fail, False
    return CIStatus.none, False


async def _alert_counts(
    adapter: GitHubAdapter, gh: GitHub, cid: str, owner: str, repo: str
) -> AlertCounts:
    # The dependabot alerts endpoint is cursor-paginated (rejects ?page=), so it needs the
    # Link/after cursor pager rather than the page-number _paged helper.
    data = await _paged_cursor(
        adapter,
        gh,
        cid,
        f"/repos/{owner}/{repo}/dependabot/alerts",
        {"state": "open", "per_page": 100},
        project=_project_alerts,
    )
    counts = {"critical": 0, "high": 0, "moderate": 0, "low": 0}
    for alert in data:
        sev = (alert.get("security_advisory") or {}).get("severity") or (
            alert.get("security_vulnerability") or {}
        ).get("severity")
        if sev in counts:
            counts[sev] += 1
    return AlertCounts(**counts)


# --------------------------------------------------------------------------- inventory
# What this adapter reads to decide each catalog check (spec 004). Rendered into
# docs/checks.md and the catalog API; a test fails when a catalog check is missing here or
# when an interrogation's `evaluated` set disagrees with the `evaluated` flags below.
_FILES = Capability.read_files
_SETTINGS = Capability.read_settings
_ALERTS = Capability.read_alerts
_NO_FILES = "unknown (missing_permission) without file reads or on a 403"
_NO_WORKFLOWS = (
    f"{_NO_FILES}; undeterminable when the workflow directory cannot be listed (never a "
    "pass by vacuity, never a fail for what went unread)"
)
_NO_DOCKERFILE = (
    "unknown (missing_permission) without file reads or when the `Dockerfile` read is refused; "
    "undeterminable when it is there but unreadable"
)
_NO_SETTINGS = "unknown (missing_permission) without settings reads or on a 403"
_NO_ALERTS = "unknown (missing_permission) without alert reads or on a 403; undeterminable on any other response"

OBSERVATIONS: dict[str, CheckObservation] = {
    "dependabot_alerts": CheckObservation(
        "`GET /repos/{o}/{r}/vulnerability-alerts`: 204 enabled → pass, 404 disabled → fail",
        _ALERTS,
        _NO_ALERTS,
    ),
    "dependabot_security_updates": CheckObservation(
        "`GET /repos/{o}/{r}/automated-security-fixes`: enabled and not paused → pass; disabled, paused or 404 → fail",
        _ALERTS,
        _NO_ALERTS,
    ),
    "private_vulnerability_reporting": CheckObservation(
        "`GET /repos/{o}/{r}/private-vulnerability-reporting` (repository metadata read): `enabled` true → pass, false → fail. Not applicable, and not read, when the repo body says the repository is private or internal",
        None,
        "unknown (missing_permission) on a 403; unavailable on a 400/410/422 (GitHub's documented error where the feature does not exist); undeterminable on a 404 or any other response",
    ),
    "dependency_graph": CheckObservation(
        "`GET /repos/{o}/{r}/dependency-graph/compare/{head}...{head}` (the call the dependency-review action makes): 200 → pass; 403 naming the dependency graph on a public, non-fork repo → fail",
        _FILES,
        "unknown (missing_permission) without file reads or on a permission 403; undeterminable on a private or forked repo's 403 (GitHub gives the same refusal for no Advanced Security), on an empty default branch, a 404 or any other response",
    ),
    "dependabot_updates": CheckObservation(
        "Default-branch tree (one read at the head commit): a Dependabot (`.github/dependabot.yml`) or Renovate config file exists",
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
        "`.github/workflows/*` reference `actions/dependency-review-action`. Workflow presence only: whether the dependency graph it needs is enabled is the `dependency_graph` check. Not applicable when the repo body says the repository is private or internal",
        _FILES,
        _NO_WORKFLOWS,
    ),
    "actions_pinned_sha": CheckObservation(
        "`.github/workflows/*`: every `uses:` ref is pinned to a 40-hex commit SHA. Not applicable when there is no workflow file",
        _FILES,
        _NO_WORKFLOWS,
    ),
    "sbom": CheckObservation(
        "A committed SBOM file, or a workflow that runs an SBOM generator (syft, CycloneDX, SPDX)",
        _FILES,
        _NO_WORKFLOWS,
    ),
    "binary_artifacts": CheckObservation(
        "Recursive git tree of the default branch contains no executable/compiled artifacts",
        _FILES,
        "unknown (missing_permission) without file reads or on a 403; undeterminable when the tree is truncated or unreadable",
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
        "A PR-title/commitlint action in `.github/workflows/*` or a commitlint config file",
        _FILES,
        _NO_WORKFLOWS,
    ),
    "changelog": CheckObservation(
        "Default-branch tree (one read at the head commit): `CHANGELOG.md` or `CHANGELOG` exists",
        _FILES,
        _NO_FILES,
    ),
    "release_health": CheckObservation(
        "Latest release date vs the default-branch HEAD commit date; fails at ≥ 14 days unreleased. Not applicable when `releases/latest` reports no release",
        None,
        "pass when no commit is unreleased; unknown (missing_permission) when the latest-release read is refused, (undeterminable) when it or the head commit has no usable date",
    ),
    "ci_workflow_green": CheckObservation(
        "The latest Actions run on the default branch: success → pass; failure, timed-out or cancelled → fail. No run and no workflow in `.github/workflows` (no CI configured) → fail",
        None,
        "unknown (undeterminable) when workflows exist but have not run yet, the run is still in progress, the runs or the workflow directory cannot be read, or without file reads",
    ),
    "ci_tests_on_pr": CheckObservation(
        "`.github/workflows/*`: at least one workflow triggers `on: pull_request`",
        _FILES,
        _NO_WORKFLOWS,
    ),
    "signed_releases": CheckObservation(
        "A signing/provenance action (cosign, sigstore, SLSA) in a workflow, or signature assets on the latest release. Not applicable when `releases/latest` reports no release",
        _FILES,
        _NO_WORKFLOWS,
    ),
    "branch_protection": CheckObservation(
        "`GET /repos/{o}/{r}/branches/{default}/protection`: 200 → pass, 404 → fail",
        _SETTINGS,
        _NO_SETTINGS,
    ),
    "codeowners": CheckObservation(
        "Default-branch tree (one read at the head commit): `CODEOWNERS` at the root, `.github/` or `docs/`",
        _FILES,
        _NO_FILES,
    ),
    "default_branch": CheckObservation(
        "Repo metadata `default_branch` equals `main`",
        None,
        "carried forward from the last snapshot when the repo resource returns 304",
    ),
    "signed_commits": CheckObservation(
        "`required_signatures.enabled` from the `GET …/branches/{default}/protection` body (the dedicated `…/protection/required_signatures` read only when the body omits it): `true` → pass; `false` or unprotected (404) → fail",
        _SETTINGS,
        _NO_SETTINGS,
    ),
    "security_md": CheckObservation(
        "Default-branch tree (one read at the head commit): `SECURITY.md` at the root or `.github/`",
        _FILES,
        _NO_FILES,
    ),
    "secret_scanning": CheckObservation(
        "Repo metadata `security_and_analysis`: secret scanning AND push protection `enabled`. Not applicable when the repo body says the repository is private or internal",
        None,
        "unknown (missing_permission) when `security_and_analysis` is omitted (non-admin token, some plans)",
    ),
    "code_scanning": CheckObservation(
        "`GET /repos/{o}/{r}/code-scanning/analyses`: 200 → pass, 404 → fail",
        _SETTINGS,
        _NO_SETTINGS,
    ),
    "two_fa": CheckObservation(
        "`GET /orgs/{owner}` `two_factor_requirement_enabled`: true → pass, false → fail. Not applicable when the repo body's `owner.type` is `User`",
        Capability.read_org_policy,
        "unknown (missing_permission) without org-policy reads, on a 403, or when the field is hidden from a non-owner",
    ),
    "workflow_permissions": CheckObservation(
        "`GET /repos/{o}/{r}/actions/permissions/workflow`: default `read` → pass; `write` or 404 → fail",
        _SETTINGS,
        _NO_SETTINGS,
    ),
    "dangerous_workflow": CheckObservation(
        "`.github/workflows/*` free of script-injection and untrusted-checkout (`pull_request_target`) patterns. Not applicable when there is no workflow file",
        _FILES,
        _NO_WORKFLOWS,
    ),
    "license": CheckObservation(
        "Repo metadata `license` (GitHub's license detection; the SPDX id is shown as evidence)",
        None,
        "carried forward from the last snapshot when the repo resource returns 304",
    ),
    "readme": CheckObservation(
        "Default-branch tree (one read at the head commit): `README.md`, `README.rst` or `README`",
        _FILES,
        _NO_FILES,
    ),
    "description": CheckObservation(
        "Repo metadata: a non-empty `description` AND at least one topic",
        None,
        "carried forward from the last snapshot when the repo resource returns 304",
    ),
    "templates": CheckObservation(
        "Default-branch tree (one read at the head commit): `.github/ISSUE_TEMPLATE` or `.github/PULL_REQUEST_TEMPLATE.md`",
        _FILES,
        _NO_FILES,
    ),
    "contributing": CheckObservation(
        "Default-branch tree (one read at the head commit): `CONTRIBUTING.md` at the root, `.github/` or `docs/`",
        _FILES,
        _NO_FILES,
    ),
    "readme_badges": CheckObservation(
        "README text (blob at the head commit, remembered by SHA): a `<!-- Badges -->` block under the title, badges in order (release, CI, CodeQL, coverage, security policy, license, then MSRV for a `Cargo.toml` crate), cross-checked against `.github/workflows/*`, `code_scanning`, `security_md` and the detected license; vanity or hard-coded status badges fail",
        _FILES,
        "unknown (missing_permission) without file reads or on a 403; undeterminable when a cross-check cannot be settled (e.g. any coverage badge, whose gating Hangar cannot observe)",
    ),
}
