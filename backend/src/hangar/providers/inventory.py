"""Per-provider check inventory (spec 004): what each adapter observes for each check.

The provider seam owns all platform wording; this module only collects each adapter's
declared ``OBSERVATIONS`` table and resolves the best remediation action an adapter's
declared capabilities allow. ``docs/checks.md`` (``scripts/check_inventory.py``) and the
catalog API are rendered from it, so a new catalog check cannot silently go undocumented.
"""

from __future__ import annotations

from hangar.domain.models import Check, RemediationTier, UnknownReason, tier_label
from hangar.providers.base import CheckObservation, provider_name
from hangar.providers.gitea import detection as gitea_detection
from hangar.providers.github import detection as github_detection
from hangar.providers.registry import get_provider

# Display order: the reference adapter first.
_TABLES: dict[str, dict[str, CheckObservation]] = {
    "github": github_detection.OBSERVATIONS,
    "gitea": gitea_detection.OBSERVATIONS,
}


def observations_by_provider() -> dict[str, dict[str, CheckObservation]]:
    """provider_type -> {check_id -> observation}."""
    return dict(_TABLES)


def best_tier_label(check: Check, provider_type: str) -> str:
    """The highest remediation tier the adapter's declared capabilities allow for ``check``.

    A connection's granted capabilities can only narrow this further (read-only → deep-link,
    then report), so this is the ceiling per provider. A check the platform does not have at
    all (``unknown_reason`` *unavailable*) is ``Report``: there is no setting to link to (#213).
    """
    obs = _TABLES.get(provider_type, {}).get(check.id)
    if obs is not None and obs.unknown_reason is UnknownReason.unavailable:
        return tier_label(RemediationTier.report)
    adapter = get_provider(provider_type)
    return tier_label(check.tier_for(adapter.declared_capabilities()))


def check_observations(check: Check) -> list[dict]:
    """Serializable per-provider observations for one check (the catalog API shape)."""
    out = []
    for ptype, table in _TABLES.items():
        obs = table.get(check.id)
        if obs is None:
            continue
        out.append(
            {
                "provider": ptype,
                "provider_name": provider_name(ptype),
                "observation": obs.observation,
                "capability": obs.capability.value if obs.capability else None,
                "fallback": obs.fallback,
                "evaluated": obs.evaluated,
                "best_tier_label": best_tier_label(check, ptype),
            }
        )
    return out
