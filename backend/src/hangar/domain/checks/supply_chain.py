"""Supply-chain checks (group: Supply chain)."""

from __future__ import annotations

from hangar.domain.models import ApplicabilityRule, Check, RemediationTier, RepoTrait

from ._caps import PUBLIC_ONLY_PAID, caps_for_tier

_G = "Supply chain"

CHECKS: list[Check] = [
    Check(
        id="dependabot_alerts",
        label="Dependabot alerts enabled",
        group=_G,
        tier=RemediationTier.patch,
        required_capabilities=caps_for_tier(RemediationTier.patch),
        evidence_fail="Alerts disabled",
        doc_url="https://docs.github.com/en/code-security/dependabot/dependabot-alerts",
    ),
    Check(
        # Distinct from `dependabot_alerts`: alerts only *tell* you a vulnerable dependency
        # is present, security updates are what open the fixing PR. A repo can sit with
        # alerts on and updates off, accruing known-vulnerable deps that nothing acts on.
        # GitHub gates this on the dependency graph + alerts, so this check failing while
        # `dependabot_alerts` also fails is expected — fix alerts first.
        id="dependabot_security_updates",
        label="Dependabot security updates enabled",
        group=_G,
        tier=RemediationTier.patch,
        required_capabilities=caps_for_tier(RemediationTier.patch),
        evidence_fail="Security updates disabled — alerts are raised but no fix PR is opened",
        doc_url="https://docs.github.com/en/code-security/dependabot/dependabot-security-updates",
    ),
    Check(
        # Passes when Dependabot OR Renovate version updates are configured (id kept stable).
        id="dependabot_updates",
        label="Version updates configured",
        group=_G,
        tier=RemediationTier.pr,
        required_capabilities=caps_for_tier(RemediationTier.pr),
        evidence_fail="No Dependabot or Renovate update config",
        doc_url="https://docs.github.com/en/code-security/dependabot/dependabot-version-updates",
    ),
    Check(
        id="cooldown",
        label="Update cooldown ≥ target",
        group=_G,
        tier=RemediationTier.pr,
        required_capabilities=caps_for_tier(RemediationTier.pr),
        has_target=True,
        default_target=7,
        evidence_fail="No update cooldown configured (Dependabot cooldown / Renovate minimumReleaseAge)",
    ),
    Check(
        id="lockfile",
        label="Lockfile present",
        group=_G,
        tier=RemediationTier.report,
        required_capabilities=caps_for_tier(RemediationTier.report),
        evidence_fail="No lockfile committed",
        applies_when=ApplicabilityRule(
            any_of=[RepoTrait.package_manifest],
            description=(
                "Repositories with a package.json, pyproject.toml, Cargo.toml, go.mod, Gemfile, "
                "composer.json or Pipfile"
            ),
        ),
    ),
    Check(
        # Workflow presence ONLY. Whether the dependency graph the action needs is enabled is
        # the separate `dependency_graph` check below — the pass evidence says so rather than
        # implying dependency review actually runs (spec 004).
        id="dep_review",
        label="Dependency review workflow present",
        group=_G,
        tier=RemediationTier.link,
        required_capabilities=caps_for_tier(RemediationTier.link),
        evidence_fail="Dependency-review action absent",
        evidence_pass=(
            "Dependency-review action found in a workflow; whether the dependency graph it "
            'needs is enabled is the separate "Dependency graph enabled" check'
        ),
        doc_url="https://github.com/actions/dependency-review-action",
        # The action is free on public repositories; on a private one it needs a paid
        # code-security add-on (catalog v3).
        applies_when=PUBLIC_ONLY_PAID,
    ),
    Check(
        # The feature `dep_review`'s action needs (#110): a repo can pass `dep_review` and
        # `dependabot_alerts` while dependency review fails at runtime because the graph is
        # off. Link tier, never settings_patch: no REST write reliably enables the graph per
        # repo, and a settings write that cannot converge would report a false success.
        id="dependency_graph",
        label="Dependency graph enabled",
        group=_G,
        tier=RemediationTier.link,
        required_capabilities=caps_for_tier(RemediationTier.link),
        evidence_fail="Dependency graph disabled — dependency review cannot run",
        evidence_pass="The dependency graph answered a dependency-review comparison",
        doc_url="https://docs.github.com/en/code-security/supply-chain-security/understanding-your-software-supply-chain/about-the-dependency-graph",
    ),
    # FR-009 addition (data definition, not in the prototype's 20-check seed):
    Check(
        id="actions_pinned_sha",
        label="Actions pinned to SHA",
        group=_G,
        tier=RemediationTier.link,
        required_capabilities=caps_for_tier(RemediationTier.link),
        evidence_fail="Workflow uses mutable action tags, not pinned SHAs",
        doc_url="https://docs.github.com/en/actions/security-for-github-actions/security-guides/security-hardening-for-github-actions",
        applies_when=ApplicabilityRule(
            any_of=[RepoTrait.has_workflows],
            description="Repositories with CI workflows",
        ),
    ),
    Check(
        # Report-tier: producing/publishing an SBOM is a release-workflow change the operator
        # authors; Hangar surfaces the gap rather than committing a non-functional stub.
        id="sbom",
        label="SBOM generated",
        group=_G,
        tier=RemediationTier.report,
        required_capabilities=caps_for_tier(RemediationTier.report),
        evidence_fail="No SBOM file committed and no SBOM-generating workflow",
        doc_url="https://www.cisa.gov/sbom",
    ),
    Check(
        # Report-tier: removing committed binaries is a hand cleanup, not a synthesizable PR.
        id="binary_artifacts",
        label="No committed binaries",
        group=_G,
        tier=RemediationTier.report,
        required_capabilities=caps_for_tier(RemediationTier.report),
        evidence_fail="Executable/compiled binary artifacts committed to the repo",
        doc_url="https://github.com/ossf/scorecard/blob/main/docs/checks.md#binary-artifacts",
    ),
    Check(
        # Report-tier: pinning Docker base images by digest is a hand edit across Dockerfiles.
        id="pinned_deps",
        label="Docker base images pinned",
        group=_G,
        tier=RemediationTier.report,
        required_capabilities=caps_for_tier(RemediationTier.report),
        evidence_fail="Dockerfile FROM uses a mutable tag, not a @sha256 digest",
        doc_url="https://docs.docker.com/build/building/best-practices/",
        applies_when=ApplicabilityRule(
            any_of=[RepoTrait.has_dockerfile],
            description="Repositories with a Dockerfile at the root",
        ),
    ),
]
