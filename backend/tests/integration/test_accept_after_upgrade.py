"""Accepting preview checks on an install upgraded from v0.3.11 (owner report, issue #263).

The owner upgraded 0.3.11 → 0.5.1, accepted every new check fleet-wide after the impact
preview, and saw his repo's dashboard score not move. Reproduced here against the real v0.3.11
database fixture, the real migrations, the real GitHub detector (under respx) and the real
endpoints the Catalog and the dashboard call:

- **Not yet synced since the upgrade.** The v0.3.11 snapshot predates what this version records
  (``evaluated``, repository facts), so the repo has no figure (``awaiting_evaluation``) before
  and after the accept — the accepted checks have not been evaluated there. That is honest,
  but the preview used to say only "No repo's score changes": it now names the reason per repo
  (``no_change_reason: awaiting_sync``) and counts them (``awaiting_sync_count``), and the
  next sync does score the accepted checks.
- **Synced since the upgrade.** The preview's figure is exactly what the dashboard then reads:
  no stale cache, no other policy or scope between the accept and the read.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from hangar.domain.checks import CATALOG
from hangar.domain.models import Repo, ScoreBreakdown, UnmeasuredReason
from hangar.domain.policy import default_policy, score_breakdown
from hangar.persistence.db import get_sessionmaker
from hangar.providers.base import DiscoveredRepo, Discovery
from hangar.providers.github.adapter import GitHubAdapter
from hangar.services import sync as sync_mod
from hangar.services.score_impact import no_change_reason
from hangar.services.sync import SyncService
from tests.applicability_helpers import ALL_FACTS
from tests.integration.test_check_applicability import API, _conn, _fallback, _github
from tests.recovery_helpers import LIVE_ID, load_fixture, use_database

REPO = "hangar"  # the fixture's live connection repo, cached by v0.3.11


def _run(coro):  # noqa: ANN001, ANN202
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class _LiveGitHub:
    """The fixture's live connection, read through the real GitHub detector (respx-served)."""

    provider_type = "github"
    default_auth_mode = "PAT"

    def __init__(self) -> None:
        self.inner = GitHubAdapter()

    async def discover_repos(self, connection):  # noqa: ANN001, ANN201
        return Discovery([DiscoveredRepo(name=REPO, provider_id="7")], complete=True)

    async def interrogate(self, connection, repo_ref, *, previous=None):  # noqa: ANN001, ANN201
        conn = _conn()
        prior = previous.model_copy(update={"connection_id": conn.id}) if previous else None
        repo = await self.inner.interrogate(conn, repo_ref, previous=prior)
        assert repo is not None
        return repo.model_copy(update={"connection_id": connection.id})

    def __getattr__(self, name: str):  # noqa: ANN204
        return getattr(self.inner, name)


def _sync(monkeypatch: pytest.MonkeyPatch, provider: _LiveGitHub | None = None) -> int:
    """One refresh of the live connection — what Providers → Refresh runs in the background
    (``POST /providers/{id}/sync`` → ``SyncService.sync_connection``). Returns how many repo
    bodies the provider answered ``304`` (the repo-body ETag carry-forward)."""
    live = provider or _LiveGitHub()
    monkeypatch.setattr(sync_mod, "provider_for", lambda conn: live)
    with respx.mock(base_url=API, assert_all_called=False) as mock:
        body = mock.get(f"{API}/repos/acme/{REPO}", headers={"If-None-Match": '"r1"'}).mock(
            return_value=httpx.Response(304, headers={"ETag": '"r1"'})
        )
        _github(mock, files={"README.md": "# hangar\n\nA repo.\n"}, tree=["README.md"])
        _fallback(mock)
        _run(SyncService(get_sessionmaker()).sync_connection(LIVE_ID))
        return body.call_count


def _dashboard_row(client: TestClient) -> dict:
    """The live repo's row as the dashboard (fleet overview) serves it."""
    body = client.get("/api/v1/fleet/overview", params={"connection": LIVE_ID}).json()
    return next(r for r in body["repos"] if r["id"] == REPO)


def _accept_all(client: TestClient) -> tuple[dict, dict]:
    """What the Catalog's "Accept all…" does: preview at install scope, then confirm."""
    ids = [c["id"] for c in client.get("/api/v1/catalog").json()["new_checks"]]
    assert ids, "an install upgraded from v0.3.11 has preview checks"
    req = {"scope": "install", "check_ids": ids}
    preview = client.post("/api/v1/policy/acceptance/preview", json=req)
    assert preview.status_code == 200, preview.text
    applied = client.post("/api/v1/policy/acceptance", json=req)
    assert applied.status_code == 200, applied.text
    return preview.json(), applied.json()


@pytest.fixture
def upgraded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    db = load_fixture(tmp_path / "data" / "hangar.db")
    use_database(monkeypatch, db)
    from hangar.main import create_app

    with TestClient(create_app()) as client:
        yield client


def test_unsynced_upgrade_says_the_figure_waits_for_the_next_sync(
    upgraded: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _dashboard_row(upgraded)
    assert before["hygiene_pct"] is None
    assert before["score"]["unmeasured_reason"] == "awaiting_evaluation"

    impact, applied = _accept_all(upgraded)
    row = next(r for r in impact["repos"] if (r["connection_id"], r["repo_id"]) == (LIVE_ID, REPO))
    # The scored set changes, the figure does not — and the preview says why.
    assert row["added"] and row["score_changes"] is False
    assert row["no_change_reason"] == "awaiting_sync"
    assert (
        row["before"]["unmeasured_reason"]
        == row["after"]["unmeasured_reason"]
        == ("awaiting_evaluation")
    )
    assert impact["awaiting_sync_count"] >= 1
    assert impact["awaiting_sync_count"] == sum(
        1 for r in impact["repos"] if r["no_change_reason"] == "awaiting_sync"
    )
    assert applied["impact"] == impact

    # The dashboard agrees with the preview: still no figure, still waiting on a sync.
    after = _dashboard_row(upgraded)
    assert after["hygiene_pct"] is None
    assert after["score"]["unmeasured_reason"] == "awaiting_evaluation"
    assert after["score"]["denominator"] == row["after"]["denominator"]

    # The next sync scores the accepted checks: the figure appears with them in it.
    _sync(monkeypatch)
    synced = _dashboard_row(upgraded)
    assert synced["score"]["measured"] is True and synced["hygiene_pct"] is not None
    assert synced["score"]["preview"] == 0
    detail = upgraded.get(f"/api/v1/repos/{LIVE_ID}/{REPO}").json()
    findings = {c["id"]: c for g in detail["check_groups"] for c in g["checks"]}
    for check_id in row["added"]:
        assert findings[check_id]["scored"] is True
        assert findings[check_id]["unknown_reason"] != "not_evaluated", check_id


def test_synced_upgrade_moves_the_dashboard_figure_the_preview_promised(
    upgraded: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sync(monkeypatch)
    before = _dashboard_row(upgraded)
    assert before["score"]["measured"] is True

    impact, _ = _accept_all(upgraded)
    row = next(r for r in impact["repos"] if (r["connection_id"], r["repo_id"]) == (LIVE_ID, REPO))
    assert row["before"]["score_pct"] == before["hygiene_pct"]
    assert row["score_changes"] is True and row["no_change_reason"] is None

    after = _dashboard_row(upgraded)
    assert after["hygiene_pct"] == row["after"]["score_pct"] != before["hygiene_pct"]
    assert (after["score"]["numerator"], after["score"]["denominator"]) == (
        row["after"]["numerator"],
        row["after"]["denominator"],
    )
    # Every repo-detail read agrees with the dashboard.
    detail = upgraded.get(f"/api/v1/repos/{LIVE_ID}/{REPO}").json()
    assert detail["score"]["score_pct"] == after["hygiene_pct"]


# ------------------------------------------------------------------- no_change_reason
def _b(**kw: object) -> ScoreBreakdown:
    return ScoreBreakdown(**kw)  # type: ignore[arg-type]


def test_no_change_reason_names_each_way_a_figure_can_stay_put() -> None:
    moved = (_b(measured=True, score_pct=50), _b(measured=True, score_pct=40))
    assert no_change_reason(*moved) is None
    waiting = _b(unmeasured_reason=UnmeasuredReason.awaiting_evaluation)
    assert no_change_reason(waiting, waiting) == "awaiting_sync"
    nothing = _b(unmeasured_reason=UnmeasuredReason.nothing_determined)
    assert no_change_reason(nothing, nothing) == "not_measured"
    same = _b(measured=True, score_pct=50, numerator=5, denominator=10)
    assert no_change_reason(same, same.model_copy()) == "not_counted"
    rounded = _b(measured=True, score_pct=50, numerator=6, denominator=12)
    assert no_change_reason(same, rounded) == "same_figure"
    # Gaining a figure is a change, not "no change".
    assert no_change_reason(waiting, _b(measured=True, score_pct=10)) is None


def test_a_check_that_does_not_apply_is_not_counted() -> None:
    """A private repo accepting private vulnerability reporting (public repositories only)."""
    from hangar.domain.models import RepoTrait, TraitObservation

    traits = dict(ALL_FACTS)
    traits[RepoTrait.public] = TraitObservation(value=False, evidence="private")
    repo = Repo(id="r", connection_id="c", evaluated=list(CATALOG), traits=traits)
    before = default_policy()
    after = default_policy(3)
    pvr = "private_vulnerability_reporting"
    assert not before.is_enabled(pvr) and after.is_enabled(pvr)
    only_pvr = after.model_copy(deep=True)
    only_pvr.entries = [e for e in only_pvr.entries if e.check_id != "readme_badges"]
    b, a = score_breakdown(repo, before), score_breakdown(repo, only_pvr)
    assert no_change_reason(b, a) == "not_counted"


def test_a_refresh_after_accepting_scores_the_accepted_checks_even_on_a_304(
    upgraded: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's second data point: Refresh after accepting did not move the figure.

    Refresh re-interrogates every repo (in fair order, within the #226 budget). Detection is
    policy-independent — a preview check is evaluated on every poll, scored or not — so a repo
    synced by this version already carries an evaluation for every check it accepts, and the
    figure moves at the accept. A refresh whose repo body revalidates with a ``304`` carries
    forward only the body-derived (baseline) checks; the accepted checks are read fresh and
    stay evaluated, so the refreshed figure is the one the preview promised."""
    live = _LiveGitHub()
    assert _sync(monkeypatch, live) == 0  # first read: full
    impact, _ = _accept_all(upgraded)
    row = next(r for r in impact["repos"] if (r["connection_id"], r["repo_id"]) == (LIVE_ID, REPO))
    accepted = _dashboard_row(upgraded)
    assert accepted["hygiene_pct"] == row["after"]["score_pct"]

    assert _sync(monkeypatch, live) == 1  # the refresh: repo body answered 304
    refreshed = _dashboard_row(upgraded)
    assert refreshed["hygiene_pct"] == row["after"]["score_pct"]
    assert refreshed["score"]["unknown_by_reason"].get("not_evaluated", 0) == 0
    detail = upgraded.get(f"/api/v1/repos/{LIVE_ID}/{REPO}").json()
    findings = {c["id"]: c for g in detail["check_groups"] for c in g["checks"]}
    for check_id in row["added"]:
        assert findings[check_id]["scored"] is True
        assert findings[check_id]["unknown_reason"] != "not_evaluated", check_id


@respx.mock(base_url=API, assert_all_called=False)
async def test_a_304_never_carries_forward_from_a_snapshot_that_recorded_no_evaluations(
    respx_mock: respx.MockRouter,
) -> None:
    """A repo-body ``304`` reuses the previous snapshot's body-derived checks only when that
    snapshot recorded evaluating them. A pre-#204 snapshot (v0.3.11's, ``evaluated`` NULL)
    did not: its recorded fails would be carried and every other body check called evaluated —
    a pass by omission — so the adapter reads the body in full instead."""
    revalidated = respx_mock.get(
        f"{API}/repos/acme/{REPO}", headers={"If-None-Match": '"r1"'}
    ).mock(return_value=httpx.Response(304, headers={"ETag": '"r1"'}))
    _github(respx_mock, files={"README.md": "# hangar\n"}, tree=["README.md"])
    _fallback(respx_mock)
    adapter = GitHubAdapter()
    first = await adapter.interrogate(_conn(), REPO)
    assert first is not None and "description" not in first.fails

    # A modern previous snapshot: the 304 is used and the body checks carried.
    carried = await adapter.interrogate(_conn(), REPO, previous=first)
    assert revalidated.call_count == 1 and carried is not None
    assert {"license", "description"} <= set(carried.evaluated or [])

    legacy = first.model_copy(
        update={"evaluated": None, "fails": ["description"], "description": "stale"}
    )
    fresh = await adapter.interrogate(_conn(), REPO, previous=legacy)
    assert revalidated.call_count == 2  # the 304 came back, and was not acted on
    assert fresh is not None
    assert "description" not in fresh.fails  # decided from the body just re-read, not carried
    assert fresh.description == "d"
