"""Security checks (group: Security)."""

from __future__ import annotations

from hangar.domain.models import (
    ApplicabilityRule,
    Check,
    OverrideEffect,
    RemediationTier,
    RepoTrait,
)

from ._caps import PUBLIC_ONLY_PAID, caps_for_tier

_G = "Security"

CHECKS: list[Check] = [
    Check(
        id="security_md",
        label="SECURITY.md present",
        group=_G,
        tier=RemediationTier.pr,
        required_capabilities=caps_for_tier(RemediationTier.pr),
        evidence_fail="SECURITY.md missing",
        doc_url="https://docs.github.com/en/code-security/getting-started/adding-a-security-policy-to-your-repository",
    ),
    Check(
        id="secret_scanning",
        label="Secret scanning + push protection",
        group=_G,
        tier=RemediationTier.link,
        required_capabilities=caps_for_tier(RemediationTier.link),
        evidence_fail="Secret scanning off",
        doc_url="https://docs.github.com/en/code-security/secret-scanning",
        # Free on public repositories, a paid add-on on private ones (catalog v3).
        applies_when=PUBLIC_ONLY_PAID,
    ),
    Check(
        # Lets anyone report a vulnerability privately instead of in a public issue. GitHub
        # offers it on public repositories only, so a private repository is not applicable.
        # Settings tier: one REST write turns it on and a read gives back exactly that toggle,
        # so the write can be verified (spec 009).
        id="private_vulnerability_reporting",
        label="Private vulnerability reporting enabled",
        group=_G,
        tier=RemediationTier.patch,
        required_capabilities=caps_for_tier(RemediationTier.patch),
        evidence_fail="Private vulnerability reporting off — reporters have no private channel",
        evidence_pass="The provider reports private vulnerability reporting enabled",
        doc_url="https://docs.github.com/en/code-security/security-advisories/working-with-repository-security-advisories/configuring-private-vulnerability-reporting-for-a-repository",
        introduced_in=3,
        applies_when=ApplicabilityRule(
            any_of=[RepoTrait.public],
            description="Public repositories (the provider offers it on public repositories only)",
            # It does not exist on a private repository: an applies override there is
            # override_without_subject, never a fail whose fix cannot run.
            override_effect=OverrideEffect.no_subject,
        ),
    ),
    Check(
        id="code_scanning",
        label="Code scanning (CodeQL)",
        group=_G,
        tier=RemediationTier.link,
        required_capabilities=caps_for_tier(RemediationTier.link),
        evidence_fail="CodeQL workflow not found",
        doc_url="https://codeql.github.com/",
    ),
    Check(
        id="two_fa",
        label="Org 2FA required",
        group=_G,
        tier=RemediationTier.link,
        required_capabilities=caps_for_tier(RemediationTier.link),
        evidence_fail="Org 2FA enforcement not on",
        doc_url="https://docs.github.com/en/organizations/keeping-your-organization-secure/managing-two-factor-authentication-for-your-organization",
        applies_when=ApplicabilityRule(
            any_of=[RepoTrait.org_owned],
            description="Repositories owned by an organization",
        ),
    ),
    # FR-009 addition (data definition, not in the prototype's 20-check seed):
    Check(
        id="workflow_permissions",
        label="Workflow permissions least-privilege",
        group=_G,
        tier=RemediationTier.link,
        required_capabilities=caps_for_tier(RemediationTier.link),
        evidence_fail="GITHUB_TOKEN defaults to write-all; no least-privilege block",
        doc_url="https://docs.github.com/en/actions/security-for-github-actions/security-guides/automatic-token-authentication",
    ),
    Check(
        # Report-tier: fixing an injectable/pwn-request workflow is a hand edit of the YAML,
        # not something Hangar can safely synthesize — surface it with evidence.
        id="dangerous_workflow",
        label="No dangerous workflow patterns",
        group=_G,
        tier=RemediationTier.report,
        required_capabilities=caps_for_tier(RemediationTier.report),
        evidence_fail="Workflow has a script-injection or untrusted-checkout (pwn-request) pattern",
        doc_url="https://securitylab.github.com/resources/github-actions-preventing-pwn-requests/",
        applies_when=ApplicabilityRule(
            any_of=[RepoTrait.has_workflows],
            description="Repositories with CI workflows",
        ),
    ),
]
