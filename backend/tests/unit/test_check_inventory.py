"""Spec 004 — the check inventory and the README are checked against the registry.

A new catalog definition cannot silently invalidate the docs: every adapter must declare an
observation for it, ``docs/checks.md`` must be regenerated, and every README count and table
row must match ``len(CATALOG)``.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

from fastapi.testclient import TestClient

from hangar.domain.checks import CATALOG, all_checks
from hangar.providers.inventory import observations_by_provider

_ROOT = Path(__file__).resolve().parents[3]
_README = _ROOT / "README.md"
_APP_FLOW = _ROOT / "backend" / "src" / "hangar" / "providers" / "github" / "app_flow.py"


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "check_inventory", _ROOT / "scripts" / "check_inventory.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_every_adapter_declares_exactly_one_observation_per_catalog_check() -> None:
    for provider, table in observations_by_provider().items():
        missing = sorted(set(CATALOG) - set(table))
        extra = sorted(set(table) - set(CATALOG))
        assert not missing, f"{provider} has no observation for {missing}"
        assert not extra, f"{provider} documents checks not in the catalog: {extra}"


def test_observations_are_described() -> None:
    for provider, table in observations_by_provider().items():
        for cid, obs in table.items():
            assert obs.observation.strip(), (provider, cid)
            assert obs.fallback.strip(), (provider, cid)


def test_docs_checks_md_matches_the_registry() -> None:
    mod = _load_script()
    committed = (_ROOT / "docs" / "checks.md").read_text(encoding="utf-8")
    assert committed == mod.render(), (
        "docs/checks.md is stale — run `python scripts/check_inventory.py render --write`"
    )
    assert mod.main(["check"]) == 0


def test_inventory_lists_every_check_and_the_dependency_graph_blind_spot() -> None:
    text = _load_script().render()
    for c in all_checks():
        assert f"`{c.id}`" in text, c.id
    assert f"**{len(CATALOG)} checks**" in text
    # #110 is now the `dependency_graph` check; what it still cannot decide (a private or
    # forked repo's refusal) stays a documented blind spot, tracked by #255.
    blind = text.split("## Blind spots", 1)[1]
    assert "Dependency graph on private and forked repositories" in blind and "#255" in blind
    assert "`dependency_graph`" in blind


def test_inventory_states_each_checks_applicability_rule() -> None:
    """Spec 018: every rule-bearing check names its rule and facts; every other check applies
    to every repository, and the inventory says so."""
    text = _load_script().render()
    table = text.split("\n## ", 1)[0]
    assert "| Applies to |" in table
    for c in all_checks():
        row = next(line for line in table.splitlines() if line.startswith(f"| `{c.id}` |"))
        if c.applies_when is None:
            assert "| every repository |" in row, c.id
            continue
        assert c.applies_when.description in row, c.id
        section = text.split(f"### `{c.id}` — ", 1)[1].split("\n### ", 1)[0]
        assert f"Applies to: **{c.applies_when.description}" in section, c.id
        for trait in c.applies_when.any_of:
            assert f"`{trait.value}`" in row and f"`{trait.value}`" in section, (c.id, trait)
        # Each adapter that evaluates the check states when it does not apply (no vacuous
        # pass). One that never evaluates it (two_fa on Gitea) reports it unknown everywhere.
        for table_ in observations_by_provider().values():
            if table_[c.id].evaluated:
                assert "Not applicable" in table_[c.id].observation, (c.id, table_[c.id])


_COUNT_RE = re.compile(r"\b(\d+)(?:-check\b| checks\b)")


# Operator and contributor docs that may state the catalog size (spec 015: CONTRIBUTING.md
# said "23-check" long after the catalog grew to 32, because only the README was checked).
_DOCS_WITH_COUNTS = (
    _ROOT / "CONTRIBUTING.md",
    _ROOT / "docs" / "operator-guide.md",
    _ROOT / "docs" / "configuration.md",
    _ROOT / "docs" / "known-limitations.md",
)


def test_readme_and_docstring_check_counts_match_the_registry() -> None:
    """README-CATALOG-COUNT: every "N checks" / "N-check" mention equals len(CATALOG)."""
    for path in (_README, _APP_FLOW, *_DOCS_WITH_COUNTS):
        counts = [int(m.group(1)) for m in _COUNT_RE.finditer(path.read_text(encoding="utf-8"))]
        if path in (_README, _APP_FLOW):
            assert counts, f"no check count found in {path.name}"
        wrong = [n for n in counts if n != len(CATALOG)]
        assert not wrong, f"{path.name} states {wrong} checks; the catalog has {len(CATALOG)}"


def test_readme_catalog_has_one_row_per_check_label() -> None:
    readme = _README.read_text(encoding="utf-8")
    section = readme.split("## What Hangar validates", 1)[1].split("\n---", 1)[0]
    section = section.split("### ", 1)[1]  # the per-group check tables, not the tier legend
    rows = re.findall(r"^\| \*\*(.+?)\*\* \| `[^`]+` \|", section, flags=re.M)
    labels = [c.label for c in all_checks()]
    assert sorted(rows) == sorted(labels), {
        "missing": sorted(set(labels) - set(rows)),
        "extra": sorted(set(rows) - set(labels)),
    }


def test_catalog_endpoint_exposes_per_provider_observations(client: TestClient) -> None:
    body = client.get("/api/v1/catalog").json()
    by_id = {c["id"]: c for grp in body["groups"] for c in grp["checks"]}
    assert set(by_id) == set(CATALOG)
    obs = {o["provider"]: o for o in by_id["dependabot_alerts"]["observations"]}
    assert set(obs) == set(observations_by_provider())
    assert obs["github"]["capability"] == "read_alerts" and obs["github"]["evaluated"] is True
    assert obs["gitea"]["evaluated"] is False  # platform gap → always unknown there
    assert obs["github"]["best_tier_label"] == "API"


def test_checks_a_platform_lacks_offer_report_not_deep_link() -> None:
    """#213: on a provider that has no such feature there is nothing to link to."""
    from hangar.domain.models import UnknownReason
    from hangar.providers.inventory import best_tier_label

    checks = {c.id: c for c in all_checks()}
    gitea = observations_by_provider()["gitea"]
    unavailable = {cid for cid, o in gitea.items() if o.unknown_reason is UnknownReason.unavailable}
    assert unavailable, "Gitea declares platform gaps"
    for cid in unavailable:
        assert best_tier_label(checks[cid], "gitea") == "Report", cid
    # The same check where the platform has it keeps its tier chain.
    assert best_tier_label(checks["dependabot_alerts"], "github") == "API"


def test_observation_reasons_match_what_the_adapter_reports() -> None:
    """The inventory's reasons are the ones Gitea's detector records at run time."""
    from hangar.domain.models import UnknownReason
    from hangar.providers.gitea import detection

    gitea = observations_by_provider()["gitea"]
    for cid, obs in gitea.items():
        if not obs.evaluated:
            assert obs.unknown_reason is not None, cid
    by_reason = {
        UnknownReason.unavailable: set(detection._GITHUB_ONLY_UNKNOWN),
        UnknownReason.not_evaluated: set(detection._UNIMPLEMENTED_UNKNOWN),
    }
    for reason, ids in by_reason.items():
        assert {c for c, o in gitea.items() if o.unknown_reason is reason} == ids, reason
