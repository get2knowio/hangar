"""The declarative check catalog (Constitution IV, FR-008/FR-009).

A *check* is pure data: an id, a human label, a group, a native remediation tier, the
capabilities each tier requires, and the evidence shown when it fails. Adding or
changing a check is a data edit here — never dashboard code. The catalog is the FR-009
baseline of 23 (the prototype's 20 seed checks plus CI-workflow-green, Actions-pinned-to-SHA
and workflow-permissions-least-privilege) extended to **33** with ten best-practice
additions: CONTRIBUTING, dangerous-workflow, SBOM, signed-releases, binary-artifacts,
signed-commits, Docker-base-image-pinning, CI-runs-on-PR, Dependabot-security-updates and
dependency-graph-enabled (#110). Those 33 are catalog **version 1**.

The catalog is versioned (issue #263). Each check records the version it was introduced in;
a stored policy records the version it was last reviewed against, and a check the policy has
no entry for is in **preview**: evaluated and shown, scored nowhere until an operator accepts
it. Version 2 adds ``readme_badges`` (34 checks, 1 in preview on every install). Version 3
adds ``private_vulnerability_reporting`` (35 checks, 2 in preview on an install whose policy
predates both) and makes ``secret_scanning`` and ``dep_review`` public-only: their feature is a
paid add-on on private repositories, so there they are ``not_applicable`` unless an operator
opts the repository in with an *applies* override.

Detection (which repos pass/fail/unknown) is performed by the provider adapters, which
populate ``Repo.fails`` / ``Repo.unknowns`` from read-only interrogation; a check that
cannot be determined for lack of scope yields ``unknown``, never a false pass/fail
(research.md §11).
"""

from __future__ import annotations

from hangar.domain.models import Check

from ._caps import caps_for_tier
from .governance import CHECKS as _governance
from .project_meta import CHECKS as _project_meta
from .release import CHECKS as _release
from .security import CHECKS as _security
from .supply_chain import CHECKS as _supply_chain

# Display order mirrors the prototype's GROUPS.
GROUPS: list[str] = ["Supply chain", "Release", "Governance", "Security", "Project meta"]

_ALL: list[Check] = [*_supply_chain, *_release, *_governance, *_security, *_project_meta]

CATALOG: dict[str, Check] = {c.id: c for c in _ALL}

# The running catalog's version: the highest ``introduced_in`` of any check (issue #263).
CATALOG_VERSION: int = max(c.introduced_in for c in _ALL)

# The version a NEW install's policy is created at. It stays at 1 when later versions add
# checks, so a fresh install and an upgraded one report the same scored set: every check added
# after version 1 starts in preview on both, until an operator accepts it (Constitution II).
BASELINE_CATALOG_VERSION: int = 1


def all_checks() -> list[Check]:
    """Catalog in canonical group/definition order."""
    ordered: list[Check] = []
    for group in GROUPS:
        ordered.extend(c for c in _ALL if c.group == group)
    return ordered


__all__ = [
    "BASELINE_CATALOG_VERSION",
    "CATALOG",
    "CATALOG_VERSION",
    "GROUPS",
    "all_checks",
    "caps_for_tier",
]
