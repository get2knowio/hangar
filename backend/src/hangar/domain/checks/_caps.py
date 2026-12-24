"""Shared capability-requirement helper for check definitions.

Kept in its own module so the per-group check modules can import it without a circular
dependency on the package ``__init__`` (which imports those modules).
"""

from __future__ import annotations

from hangar.domain.models import (
    ApplicabilityRule,
    Capability,
    OverrideEffect,
    RemediationTier,
    RepoTrait,
)


def caps_for_tier(tier: RemediationTier) -> dict[RemediationTier, list[Capability]]:
    """Standard capability requirements for a check whose native tier is ``tier``.

    Every check can always degrade: link needs deep-link, report needs nothing. Write
    tiers (patch/pr) require the corresponding write capability and otherwise collapse
    to deep-link then report (FR-010, FR-018).
    """
    reqs: dict[RemediationTier, list[Capability]] = {
        RemediationTier.report: [],
        RemediationTier.link: [Capability.deep_link],
    }
    if tier is RemediationTier.patch:
        reqs[RemediationTier.patch] = [Capability.write_settings]
    elif tier is RemediationTier.pr:
        reqs[RemediationTier.pr] = [Capability.open_pull_request, Capability.read_files]
    return reqs


# Paid on private repositories (catalog v3): a public-only rule for the checks whose feature
# the provider gives away on public repositories and charges for on private ones. A private
# repository is ``not_applicable`` there by default — leaving a paid add-on off is not a hygiene
# failure — and an operator who pays for it opts the repository back in with a per-repository
# *applies* override, under which the check is evaluated normally (``public`` only scopes the
# check: ``OverrideEffect.evaluate``). See docs/scoring.md "Public vs private".
PUBLIC_ONLY_PAID = ApplicabilityRule(
    any_of=[RepoTrait.public],
    description=(
        "Public repositories (on a private one the feature is a paid add-on; opt a repository "
        "in with an applies override)"
    ),
    override_effect=OverrideEffect.evaluate,
)
