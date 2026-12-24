"""Repository facts from reads an interrogation already made (spec 018).

Both adapters record the same provider-neutral facts (:class:`hangar.domain.models.RepoTrait`)
from data already in hand — the head commit's tree, the workflow listing, the
``releases/latest`` answer, the repository body — so deriving them adds **no provider request**
(``docs/sync-cost.md``). Each builder here turns an adapter's observation into a
:class:`TraitObservation`: *yes*, *no*, or *undetermined* with a reason. A fact rests on a read;
when the read was refused, failed, truncated without settling it, or was not made for lack of
a grant, the fact is undetermined — never *no* (Constitution VIII).

Presence states are the ones ``_Files.exists`` already speaks: ``present`` / ``absent`` /
``unknown`` (the read was refused or could not settle it); ``no_grant`` means the connection
holds no file-read grant, so nothing was read.
"""

from __future__ import annotations

from hangar.domain.models import RepoTrait, TraitObservation, UnknownReason

# Root manifests of the ecosystems whose lockfile ``lockfile`` recognises: npm/yarn/pnpm/bun,
# Python (poetry/uv), Cargo, and Go, Ruby, PHP and Pipenv (#274).
MANIFEST_PATHS = (
    "package.json",
    "pyproject.toml",
    "Cargo.toml",
    "go.mod",
    "Gemfile",
    "composer.json",
    "Pipfile",
)
# The lockfiles #274 added, each with the manifest it locks. ``lockfile`` looks one of these up
# only while its manifest is not known to be absent: with a complete tree that is a lookup like
# any other, and without one it keeps the fallback probes to what they were before #274 for a
# repository of another ecosystem (a stray ``go.sum`` with no ``go.mod`` locks nothing).
MANIFEST_OF_LOCKFILE = {
    "go.sum": "go.mod",
    "Gemfile.lock": "Gemfile",
    "composer.lock": "composer.json",
    "Pipfile.lock": "Pipfile",
}
DOCKERFILE = "Dockerfile"

_NO_GRANT = "This connection has no file-read grant, so the repository's files were not read"


def _at(revision: str | None) -> str:
    return f" at {revision[:7]}" if revision else ""


def _undetermined(evidence: str, reason: UnknownReason) -> TraitObservation:
    return TraitObservation(value=None, evidence=evidence, reason=reason)


def dockerfile(state: str, revision: str | None) -> TraitObservation:
    if state == "present":
        return TraitObservation(
            value=True, evidence=f"Dockerfile at the repository root{_at(revision)}"
        )
    if state == "absent":
        return TraitObservation(
            value=False, evidence=f"No Dockerfile at the repository root{_at(revision)}"
        )
    if state == "no_grant":
        return _undetermined(_NO_GRANT, UnknownReason.missing_permission)
    return _undetermined(
        f"Whether a Dockerfile exists at the root{_at(revision)} could not be read "
        "(the tree did not settle it and the direct read was refused)",
        UnknownReason.missing_permission,
    )


def workflows(state: str, revision: str | None, directories: str) -> TraitObservation:
    if state == "present":
        return TraitObservation(
            value=True, evidence=f"Workflow files in {directories}{_at(revision)}"
        )
    if state == "absent":
        return TraitObservation(
            value=False, evidence=f"No workflow files in {directories}{_at(revision)}"
        )
    if state == "no_grant":
        return _undetermined(_NO_GRANT, UnknownReason.missing_permission)
    return _undetermined(
        f"The workflow directory ({directories}){_at(revision)} could not be listed",
        UnknownReason.undeterminable,
    )


def package_manifest(
    states: dict[str, bool | None], revision: str | None, *, no_grant: bool = False
) -> TraitObservation:
    """``states`` maps each manifest path to present / absent / not known (no read settled it).

    Only presence that a read already made settles counts: no path is probed for this fact."""
    if no_grant:
        return _undetermined(_NO_GRANT, UnknownReason.missing_permission)
    found = [p for p in MANIFEST_PATHS if states.get(p) is True]
    if found:
        return TraitObservation(
            value=True, evidence=f"{', '.join(found)} at the root{_at(revision)}"
        )
    unknown = [p for p in MANIFEST_PATHS if states.get(p) is None]
    if unknown:
        return _undetermined(
            f"Whether {', '.join(unknown)} exists at the root{_at(revision)} was not settled by "
            "the reads this sync made (no complete tree or root listing)",
            UnknownReason.undeterminable,
        )
    return TraitObservation(
        value=False,
        evidence=(
            f"No {', '.join(MANIFEST_PATHS[:-1])} or {MANIFEST_PATHS[-1]} at the root"
            f"{_at(revision)} (no package manifest of an ecosystem whose lockfile Hangar "
            "recognises)"
        ),
    )


def releases(state: str) -> TraitObservation:
    """``state``: ``present`` (a latest release was returned), ``absent`` (none published),
    ``forbidden`` (the read was refused) or anything else (the answer could not be read)."""
    if state == "present":
        return TraitObservation(
            value=True, evidence="The provider reports a latest published release"
        )
    if state == "absent":
        return TraitObservation(value=False, evidence="The provider reports no published release")
    if state == "forbidden":
        return _undetermined(
            "The latest-release read was refused", UnknownReason.missing_permission
        )
    return _undetermined(
        "The latest-release read gave no usable answer", UnknownReason.undeterminable
    )


def org_owned(owner_kind: str | None, owner: str) -> TraitObservation:
    """``owner_kind``: ``organization`` / ``user`` as the adapter read it, or None (not said)."""
    if owner_kind == "organization":
        return TraitObservation(value=True, evidence=f"Owner {owner} is an organization")
    if owner_kind == "user":
        return TraitObservation(
            value=False, evidence=f"Owner {owner} is a user account, not an organization"
        )
    return _undetermined(
        "The repository read did not say whether the owner is an organization",
        UnknownReason.undeterminable,
    )


def public(visibility: str | None) -> TraitObservation:
    """``visibility``: ``public`` / ``private`` / ``internal`` as the adapter read it from the
    repository body (``owner-private`` / ``owner-limited`` for a Gitea repository whose
    organization is not public), or None when the body did not say. Only ``public`` is public: an internal
    repository is visible inside an enterprise, never to the world."""
    if visibility == "public":
        return TraitObservation(value=True, evidence="The provider reports the repository public")
    if visibility in ("private", "internal"):
        return TraitObservation(
            value=False, evidence=f"The provider reports the repository {visibility}"
        )
    if visibility in ("owner-private", "owner-limited"):
        # Gitea: a repository not itself private, in an organization that is private or
        # limited (visible to signed-in users only), is not visible to the world.
        return TraitObservation(
            value=False,
            evidence=(
                f"The provider reports the repository's owner {visibility.removeprefix('owner-')}"
            ),
        )
    return _undetermined(
        "The repository read did not say whether the repository is public",
        UnknownReason.undeterminable,
    )


def assemble(
    *,
    dockerfile_fact: TraitObservation,
    workflows_fact: TraitObservation,
    releases_fact: TraitObservation,
    manifest_fact: TraitObservation,
    org_fact: TraitObservation,
    public_fact: TraitObservation,
) -> dict[RepoTrait, TraitObservation]:
    return {
        RepoTrait.has_dockerfile: dockerfile_fact,
        RepoTrait.has_workflows: workflows_fact,
        RepoTrait.publishes_releases: releases_fact,
        RepoTrait.package_manifest: manifest_fact,
        RepoTrait.org_owned: org_fact,
        RepoTrait.public: public_fact,
    }
