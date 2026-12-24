"""Spec 004 SC-002 — one hand-calculated fixture, every read surface, before and after refresh.

The fixture (``tests/fixtures/explainable_scores.json``) mixes two GitHub connections and a
Gitea connection (with same-named repos across connections), unknowns of every reason, a
``.hangar.json`` override, an all-suppressed repo, an open fix PR, a recorded fix and a
check no detector evaluated. Its ``expected`` block is calculated by hand. This test asserts
that Overview, Scorecard, Repo Detail and Catalog all equal the hand calculation and agree
with each other — before and after a sync refresh — and that the score-relevant subset of the
API payloads equals the committed golden file the frontend test renders from.

Regenerate the golden file ONLY after an intended change, from ``backend/``::

    python tests/integration/test_explainable_scores.py --write-golden
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hangar.domain.models import Capability, ProviderConnection, Repo, UnknownReason
from hangar.persistence.models import traits_from_json

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
FIXTURE = _FIXTURES / "explainable_scores.json"
# The golden payload lives with the frontend test that renders it: the image build type-checks
# frontend/tests with only frontend/ in its context, so the UI must not import from backend/.
GOLDEN = (
    Path(__file__).resolve().parents[3]
    / "frontend"
    / "tests"
    / "fixtures"
    / "explainable_scores.api.json"
)

_BREAKDOWN_KEYS = (
    "enabled",
    "suppressed",
    "denominator",
    "verified_pass",
    "remediated",
    "pending",
    "working",
    "fail",
    "unknown",
    "numerator",
    "score_pct",
    "coverage_pct",
    "measured",
    "unmeasured_reason",
    "unknown_by_reason",
    "not_applicable",
)


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _snapshot(r: dict) -> Repo:
    return Repo(
        id=r["id"],
        connection_id=r["connection_id"],
        fails=r["fails"],
        unknowns=r["unknowns"],
        evaluated=r["evaluated"],
        unknown_reasons={k: UnknownReason(v) for k, v in r["unknown_reasons"].items()},
        suppressions=r["suppressions"],
        traits=traits_from_json(r["traits"]),
    )


async def _seed(fx: dict) -> None:
    from hangar.persistence.db import apply_migrations, get_sessionmaker
    from hangar.persistence.models import ConnectionRow, RemediationRow
    from hangar.services.sync import SyncService

    # Seed a CURRENT (migrated and stamped) database. An unstamped create_all database is a
    # pre-Alembic legacy one to startup, which relabels credential-less connections as demo
    # (spec 007) and would turn these live fixture connections into unsynced demo ones.
    await apply_migrations()
    now = datetime.now(UTC)
    sm = get_sessionmaker()
    async with sm() as session:
        for c in fx["connections"]:
            session.add(
                ConnectionRow(
                    id=c["id"],
                    label=c["label"],
                    provider_type=c["provider_type"],
                    scope="org",
                    auth_mode="fixture",
                    granted_capabilities=c["caps"],
                    last_sync_at=now,
                    created_at=now,
                )
            )
        for rem in fx["remediations"]:
            session.add(RemediationRow(**rem, created_at=now))
        await session.commit()
        # Snapshots go through the same upsert the poller uses, so the new fields round-trip.
        svc = SyncService(sm)
        for r in fx["repos"]:
            await svc._upsert_repo(session, _snapshot(r))
        await session.commit()


class _FixtureProvider:
    """Re-interrogates every fixture repo to the same determinations (a no-drift refresh)."""

    def __init__(self, fx: dict, connection_id: str) -> None:
        self._repos = [r for r in fx["repos"] if r["connection_id"] == connection_id]

    async def list_repos(self, connection: ProviderConnection) -> list[str]:
        return [r["id"] for r in self._repos]

    async def interrogate(
        self, connection: ProviderConnection, repo_ref: str, *, previous: Repo | None = None
    ) -> Repo | None:
        return next(_snapshot(r) for r in self._repos if r["id"] == repo_ref)


def _run(coro):  # noqa: ANN001, ANN202 - test helper
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture
def fx_client(monkeypatch) -> Iterator[TestClient]:
    from hangar.config import Settings, set_settings
    from hangar.main import create_app

    monkeypatch.setenv("HANGAR_SEED_DEMO_DATA", "false")
    set_settings(Settings())
    _run(_seed(_fixture()))
    with TestClient(create_app()) as c:
        yield c


def observe(client: TestClient) -> dict:
    """The score-relevant subset of every surface — the golden payload the UI renders."""
    ov = client.get("/api/v1/fleet/overview").json()
    sc = client.get("/api/v1/fleet/scorecard").json()
    cat = client.get("/api/v1/catalog").json()
    tile = next(s for s in ov["stats"] if s["label"] == "Compliance")
    details = {}
    for row in ov["repos"]:
        key = f"{row['connection_id']}/{row['id']}"
        d = client.get(f"/api/v1/repos/{row['connection_id']}/{row['id']}").json()
        details[key] = {
            "connection_label": d["connection_label"],
            "hygiene_pct": d["hygiene_pct"],
            "pass_count": d["pass_count"],
            "suppressed_count": d["suppressed_count"],
            "score": d["score"],
            "traits": d["traits"],
            "check_groups": [
                {
                    "group": g["group"],
                    "checks": [
                        {
                            k: c[k]
                            for k in (
                                "id",
                                "label",
                                "status",
                                "determination",
                                "unknown_reason",
                                "evidence",
                                "tier_label",
                                # Preview state (issue #263): what the UI labels.
                                "policy_state",
                                "scored",
                                "accepted_scope",
                                # Applicability (spec 018): what the UI shows and why.
                                "applicability",
                            )
                        }
                        for c in g["checks"]
                    ],
                }
                for g in d["check_groups"]
            ],
        }
    return {
        "overview": {
            "summary": {
                k: ov["summary"][k]
                for k in (
                    "repo_count",
                    "compliance_pct",
                    "compliance_unmeasured_reason",
                    "measured_repo_count",
                )
            },
            "compliance_tile": tile,
            "repos": [
                {
                    k: r[k]
                    for k in ("id", "connection_id", "connection_badge", "hygiene_pct", "score")
                }
                for r in ov["repos"]
            ],
        },
        "scorecard": {
            **{
                k: sc[k]
                for k in (
                    "compliance_pct",
                    "compliance_unmeasured_reason",
                    "measured_repo_count",
                    "clear_count",
                    "repo_count",
                    "groups",
                    "checks",
                    "rollup",
                )
            },
            "rows": sc["rows"],
        },
        "repo_detail": details,
        "catalog_pass_counts": {
            c["id"]: c["pass_count"] for g in cat["groups"] for c in g["checks"]
        },
        "catalog_not_applicable_counts": {
            c["id"]: c["not_applicable_count"] for g in cat["groups"] for c in g["checks"]
        },
    }


def _assert_matches_hand_calculation(obs: dict, expected: dict) -> None:
    fleet = expected["fleet"]
    summary = obs["overview"]["summary"]
    assert summary["repo_count"] == fleet["repo_count"]
    for surface in (summary, obs["scorecard"]):
        assert surface["compliance_pct"] == fleet["compliance_pct"]
        assert surface["compliance_unmeasured_reason"] == fleet["compliance_unmeasured_reason"]
        assert surface["measured_repo_count"] == fleet["measured_repo_count"]
    assert obs["scorecard"]["clear_count"] == fleet["clear_count"]
    assert obs["overview"]["compliance_tile"]["value"] == f"{fleet['compliance_pct']}%"

    ov_rows = {f"{r['connection_id']}/{r['id']}": r for r in obs["overview"]["repos"]}
    sc_rows = {f"{r['connection_id']}/{r['repo_id']}": r for r in obs["scorecard"]["rows"]}
    assert set(ov_rows) == set(sc_rows) == set(obs["repo_detail"]) == set(expected["repos"])
    for key, exp in expected["repos"].items():
        for surface in (ov_rows[key], sc_rows[key], obs["repo_detail"][key]):
            got = {k: surface["score"][k] for k in _BREAKDOWN_KEYS}
            assert got == exp, (key, got)
            assert surface["hygiene_pct"] == exp["score_pct"], key
            assert surface["score"]["stale"] is False

    # The fleet figure is the mean of the per-repo figures shown (the trace holds).
    measured = [r["hygiene_pct"] for r in ov_rows.values() if r["score"]["measured"]]
    assert round(sum(measured) / len(measured)) == fleet["compliance_pct"]

    fail_counts = {c["id"]: c["fail_count"] for c in obs["scorecard"]["checks"]}
    for cid, n in expected["check_fail_counts"].items():
        assert fail_counts[cid] == n, cid
    for cid, n in expected["catalog_pass_counts"].items():
        assert obs["catalog_pass_counts"][cid] == n, cid
    for cid, n in expected["catalog_not_applicable_counts"].items():
        assert obs["catalog_not_applicable_counts"][cid] == n, cid
    # A check that does not apply is never a pass anywhere, and never in a denominator.
    for key, detail in obs["repo_detail"].items():
        na = [
            c["id"]
            for g in detail["check_groups"]
            for c in g["checks"]
            if c["determination"] == "not_applicable" and c["scored"]
        ]
        assert detail["score"]["not_applicable_ids"] == na, key
        # A preview check that does not apply is counted apart, never in the scored set.
        preview_na = [
            c["id"]
            for g in detail["check_groups"]
            for c in g["checks"]
            if c["determination"] == "not_applicable" and not c["scored"]
        ]
        assert detail["score"]["preview_not_applicable"] == len(preview_na), key
        assert all(
            c["status"] == "not_applicable"
            for g in detail["check_groups"]
            for c in g["checks"]
            if c["id"] in na
        ), key

    for key, findings in expected["findings"].items():
        checks = {c["id"]: c for g in obs["repo_detail"][key]["check_groups"] for c in g["checks"]}
        for cid, (det, reason) in findings.items():
            assert (checks[cid]["determination"], checks[cid]["unknown_reason"]) == (det, reason), (
                key,
                cid,
            )


def test_every_surface_matches_the_hand_calculation_before_and_after_refresh(
    fx_client, monkeypatch
) -> None:
    fx = _fixture()
    before = observe(fx_client)
    _assert_matches_hand_calculation(before, fx["expected"])

    # Refresh through the real poller path: a provider re-interrogates every repo.
    import hangar.services.sync as sync_mod

    monkeypatch.setattr(sync_mod, "provider_for", lambda conn: _FixtureProvider(fx, conn.id))
    svc = fx_client.app.state.sync
    for c in fx["connections"]:
        expected_n = sum(1 for r in fx["repos"] if r["connection_id"] == c["id"])
        assert _run(svc.sync_connection(c["id"])) == expected_n  # every repo re-interrogated

    after = observe(fx_client)
    _assert_matches_hand_calculation(after, fx["expected"])
    assert after == before

    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert before == golden, (
        "API payloads drifted from frontend/tests/fixtures/explainable_scores.api.json; if the change "
        "is intended, run `python tests/integration/test_explainable_scores.py --write-golden`"
    )


def test_fixture_connections_are_least_privilege_plausible() -> None:
    # Guard the fixture itself: capability strings are real Capability values.
    for c in _fixture()["connections"]:
        assert {Capability(x) for x in c["caps"]}


def _write_golden() -> None:
    import os
    import tempfile

    from cryptography.fernet import Fernet

    from hangar.config import Settings, set_settings
    from hangar.main import create_app
    from hangar.persistence.db import reset_engine

    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(
            {
                "HANGAR_FORWARD_AUTH": "disabled",
                "HANGAR_SECRET_KEY": os.environ.get("HANGAR_SECRET_KEY")
                or Fernet.generate_key().decode(),
                "HANGAR_DATABASE_URL": f"sqlite+aiosqlite:///{tmp}/golden.db",
                "HANGAR_SEED_DEMO_DATA": "false",
                "HANGAR_HOST": "127.0.0.1",
            }
        )
        set_settings(Settings())
        _run(reset_engine())
        _run(_seed(_fixture()))
        with TestClient(create_app()) as c:
            obs = observe(c)
        _run(reset_engine())
    _assert_matches_hand_calculation(obs, _fixture()["expected"])
    GOLDEN.write_text(json.dumps(obs, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {GOLDEN}")


if __name__ == "__main__":
    if "--write-golden" not in sys.argv:
        sys.exit("usage: python tests/integration/test_explainable_scores.py --write-golden")
    _write_golden()
