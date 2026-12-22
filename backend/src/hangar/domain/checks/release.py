"""Release-automation checks (group: Release)."""

from __future__ import annotations

from hangar.domain.models import ApplicabilityRule, Check, RemediationTier, RepoTrait

from ._caps import caps_for_tier

_G = "Release"

CHECKS: list[Check] = [
    Check(
        id="release_please",
        label="release-please configured",
        group=_G,
        tier=RemediationTier.pr,
        required_capabilities=caps_for_tier(RemediationTier.pr),
        evidence_fail="No release-please manifest",
        doc_url="https://github.com/googleapis/release-please",
    ),
    Check(
        id="conventional",
        label="Conventional commits enforced",
        group=_G,
        tier=RemediationTier.link,
        required_capabilities=caps_for_tier(RemediationTier.link),
        evidence_fail="No commitlint / PR-title workflow",
        doc_url="https://www.conventionalcommits.org/",
    ),
    Check(
        id="changelog",
        label="CHANGELOG automated",
        group=_G,
        tier=RemediationTier.report,
        required_capabilities=caps_for_tier(RemediationTier.report),
        evidence_fail="No CHANGELOG.md / release notes",
    ),
    Check(
        id="release_health",
        label="Release health / commit age",
        group=_G,
        tier=RemediationTier.report,
        required_capabilities=caps_for_tier(RemediationTier.report),
        evidence_fail="Last release behind main",
        applies_when=ApplicabilityRule(
            any_of=[RepoTrait.publishes_releases],
            description="Repositories that publish releases",
        ),
    ),
    # FR-009 addition (data definition, not in the prototype's 20-check seed):
    Check(
        id="ci_workflow_green",
        label="CI workflow green on default",
        group=_G,
        tier=RemediationTier.report,
        required_capabilities=caps_for_tier(RemediationTier.report),
        evidence_fail="Default-branch CI is failing or not configured",
    ),
    Check(
        # Report-tier: adding a pull_request-triggered CI job is an operator workflow edit.
        id="ci_tests_on_pr",
        label="CI runs on pull requests",
        group=_G,
        tier=RemediationTier.report,
        required_capabilities=caps_for_tier(RemediationTier.report),
        evidence_fail="No workflow is triggered on pull_request",
        doc_url="https://github.com/ossf/scorecard/blob/main/docs/checks.md#ci-tests",
    ),
    Check(
        # Report-tier: signing releases / emitting provenance is a release-workflow change.
        id="signed_releases",
        label="Releases signed / provenance",
        group=_G,
        tier=RemediationTier.report,
        required_capabilities=caps_for_tier(RemediationTier.report),
        evidence_fail="No release signing / provenance (cosign, sigstore, SLSA) detected",
        doc_url="https://slsa.dev/",
        applies_when=ApplicabilityRule(
            any_of=[RepoTrait.publishes_releases],
            description="Repositories that publish releases",
        ),
    ),
]
