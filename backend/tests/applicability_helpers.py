"""Repository-fact fixtures for tests (spec 018).

A snapshot without recorded facts (``Repo.traits is None``) is a legacy one whose figure waits
for the next sync. Tests about something else build snapshots with every fact *yes*, so every
catalog check applies and their arithmetic is the one they were written for.
"""

from __future__ import annotations

from hangar.domain.models import RepoTrait, TraitObservation, UnknownReason


def all_facts(value: bool | None = True, **overrides: bool | None) -> dict:
    """Every repository fact set to ``value`` (``None`` = undetermined), with per-fact overrides
    by name, e.g. ``all_facts(has_dockerfile=False)``."""
    out = {}
    for trait in RepoTrait:
        v = overrides.get(trait.value, value)
        out[trait] = TraitObservation(
            value=v,
            evidence=f"test fixture: {trait.value}={v}",
            reason=UnknownReason.undeterminable if v is None else None,
        )
    return out


ALL_FACTS = all_facts()


def all_facts_json(value: bool | None = True, **overrides: bool | None) -> dict:
    """``all_facts`` in the stored ``repos.traits`` JSON shape."""
    return {
        t.value: {"value": o.value, "evidence": o.evidence, "reason": o.reason}
        for t, o in all_facts(value, **overrides).items()
    }
