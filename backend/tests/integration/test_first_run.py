"""First-run guidance (spec 014, contracts/first-run-api.md).

Every state of the five steps, the review target and its safest action, computed from stored
state only. Live connections are added through the API; their recorded sync attempts and
cached snapshots are written directly (the sync service's own job is covered elsewhere), so each
state is exact and no provider is contacted.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from hangar.config import Settings, set_settings
from hangar.domain.models import Severity
from hangar.persistence import repositories as repo_store
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import ConnectionRow, RepoRow

STEP_IDS = ["protect_access", "encryption_key", "connect", "first_sync", "review_finding"]


@pytest.fixture
def live_client(monkeypatch) -> TestClient:
    """A fresh instance with NO demo fixtures (the quickstart's real instance)."""
    monkeypatch.setenv("HANGAR_SEED_DEMO_DATA", "false")
    set_settings(Settings())
    from hangar.main import create_app

    with TestClient(create_app()) as c:
        yield c


_SECRET = "s" * 32
_ALICE = {"Remote-User": "alice", "X-Hangar-Proxy-Secret": _SECRET}


def _protect(monkeypatch) -> TestClient:
    """Switch the per-test instance to forward-auth; the access boundary is fixed at startup,
    so a new app is created on the same database."""
    monkeypatch.setenv("HANGAR_ACCESS_MODE", "forward-auth")
    monkeypatch.setenv("HANGAR_FORWARD_AUTH_ALLOWED_USER", "alice")
    monkeypatch.setenv("HANGAR_TRUSTED_PROXY_SECRET", _SECRET)
    set_settings(Settings())
    from hangar.main import create_app

    return TestClient(create_app())


def _first_run(client: TestClient) -> dict:
    r = client.get("/api/v1/first-run")
    assert r.status_code == 200, r.text
    body = r.json()
    assert [s["id"] for s in body["steps"]] == STEP_IDS
    return body


def _step(body: dict, step_id: str) -> dict:
    return next(s for s in body["steps"] if s["id"] == step_id)


def _add(client: TestClient, label: str, *, writable: bool = False, **extra) -> str:
    payload = {
        "provider_type": "github",
        "label": label,
        "scope": "org",
        "credential": "ghp_x",
        "writable": writable,
        **extra,
    }
    r = client.post("/api/v1/providers", json=payload)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _attempt(connection_id: str, outcome: str, reason: str | None = None) -> None:
    async with get_sessionmaker()() as s:
        row = await s.get(ConnectionRow, connection_id)
        assert row is not None
        now = datetime.now(UTC)
        row.last_attempt_at = now
        row.last_attempt = {"trigger": "manual", "outcome": outcome, "reason": reason}
        if outcome == "ok":
            row.last_sync_at = now
        await s.commit()


async def _repo(connection_id: str, name: str, fails: list[str], evaluated: list[str]) -> None:
    async with get_sessionmaker()() as s:
        s.add(
            RepoRow(
                id=name,
                connection_id=connection_id,
                description=name,
                fails=fails,
                unknowns=[],
                alerts={},
                evaluated=evaluated,
                last_evaluated_at=datetime.now(UTC),
                last_attempt_at=datetime.now(UTC),
            )
        )
        await s.commit()


async def _severity(check_id: str, severity: Severity) -> None:
    async with get_sessionmaker()() as s:
        policy = await repo_store.get_policy(s)
        entry = policy.entry(check_id)
        assert entry is not None
        entry.severity = severity
        await repo_store.save_policy(s, policy)


async def _disable(check_id: str) -> None:
    async with get_sessionmaker()() as s:
        policy = await repo_store.get_policy(s)
        entry = policy.entry(check_id)
        assert entry is not None
        entry.enabled = False
        await repo_store.save_policy(s, policy)


# --------------------------------------------------------------------- fresh instance


def test_fresh_instance_in_evaluation_mode(live_client) -> None:
    body = _first_run(live_client)
    assert body["demo"] == {
        "fixture_connections": 0,
        "live_connections": 0,
        "seeding_enabled": False,
        "mixed": False,
    }
    access = _step(body, "protect_access")
    assert access["state"] == "todo"
    assert access["action"]["kind"] == "docs"
    assert access["action"]["href"] == "docs/quickstart.md#protect-access"
    assert _step(body, "encryption_key")["state"] == "done"
    connect = _step(body, "connect")
    assert connect["state"] == "todo"
    assert connect["action"] == {
        "kind": "route",
        "label": "Add a connection",
        "href": "/providers",
        "connection_id": None,
    }
    assert _step(body, "first_sync")["state"] == "todo"
    assert _step(body, "review_finding")["state"] == "todo"
    assert body["target"] is None
    assert body["complete"] is False


def test_protected_mode_marks_access_done(live_client, monkeypatch) -> None:
    with _protect(monkeypatch) as protected:
        r = protected.get("/api/v1/first-run", headers=_ALICE)
    assert r.status_code == 200, r.text
    assert _step(r.json(), "protect_access")["state"] == "done"


def test_endpoint_is_behind_the_access_boundary(live_client, monkeypatch) -> None:
    with _protect(monkeypatch) as protected:
        assert protected.get("/api/v1/first-run").status_code in (401, 403)
        forged = protected.get("/api/v1/first-run", headers={"Remote-User": "alice"})
        assert forged.status_code in (401, 403)
        bob = protected.get(
            "/api/v1/first-run", headers={"Remote-User": "bob", "X-Hangar-Proxy-Secret": _SECRET}
        )
        assert bob.status_code == 403


def test_missing_key_blocks_connect(live_client, monkeypatch) -> None:
    monkeypatch.delenv("HANGAR_SECRET_KEY", raising=False)
    set_settings(Settings())
    body = _first_run(live_client)
    key = _step(body, "encryption_key")
    assert key["state"] == "todo"
    assert key["action"]["href"] == "docs/quickstart.md#encryption-key"
    connect = _step(body, "connect")
    assert connect["state"] == "todo"
    assert "encryption key first" in connect["detail"]
    assert connect["action"]["kind"] == "docs"


# --------------------------------------------------------------------- connect / first sync


def test_connection_without_attempt_is_waiting(live_client) -> None:
    cid = _add(live_client, "gh:acme")
    body = _first_run(live_client)
    assert _step(body, "connect")["state"] == "done"
    assert "all read-only" in _step(body, "connect")["detail"]
    sync = _step(body, "first_sync")
    assert sync["state"] == "waiting"
    # Adding a connection does not sync it; the step says when it will run and offers it now.
    assert "within 5 minute(s)" in sync["detail"]
    assert sync["action"] == {
        "kind": "retry_sync",
        "label": "Sync now",
        "href": None,
        "connection_id": cid,
    }
    assert _step(body, "review_finding")["state"] == "todo"


def test_writable_connection_is_named_with_read_only_advice(live_client) -> None:
    _add(live_client, "gh:acme", writable=True)
    detail = _step(_first_run(live_client), "connect")["detail"]
    assert "writable: gh:acme" in detail
    assert "Read-only is the recommended start" in detail


def test_failed_first_attempt_needs_attention_with_retry(live_client) -> None:
    cid = _add(live_client, "gh:acme")
    live_client.portal.call(_attempt, cid, "failed", "provider_error")
    step = _step(_first_run(live_client), "first_sync")
    assert step["state"] == "attention"
    assert "'failed'" in step["detail"]
    assert "could not be reached" in step["detail"]
    assert step["action"] == {
        "kind": "retry_sync",
        "label": "Retry sync",
        "href": None,
        "connection_id": cid,
    }
    # The retry action is the existing per-connection sync endpoint.
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=httpx.Response(503))
        assert live_client.post(f"/api/v1/providers/{cid}/sync").status_code == 202


def test_partial_attempt_without_success_needs_attention(live_client) -> None:
    cid = _add(live_client, "gh:acme")
    live_client.portal.call(_attempt, cid, "partial", "listing_incomplete")
    step = _step(_first_run(live_client), "first_sync")
    assert step["state"] == "attention"
    assert "part of the repository list" in step["detail"]


def test_success_after_failure_is_done(live_client) -> None:
    cid = _add(live_client, "gh:acme")
    live_client.portal.call(_attempt, cid, "failed", "provider_error")
    live_client.portal.call(_attempt, cid, "ok")
    assert _step(_first_run(live_client), "first_sync")["state"] == "done"


# --------------------------------------------------------------------- review target


def test_read_only_connection_targets_a_provider_deep_link(live_client) -> None:
    cid = _add(live_client, "gh:acme")
    live_client.portal.call(_attempt, cid, "ok")
    live_client.portal.call(_repo, cid, "api", ["license"], ["license"])
    body = _first_run(live_client)
    target = body["target"]
    assert target["check_id"] == "license" and target["repo_id"] == "api"
    # A PR-tier check on a read-only connection degrades to a deep link (never a write),
    # built by the GitHub adapter — the core never formats a provider URL.
    assert target["action"] == "deep_link"
    assert target["href"].startswith("https://github.com/acme/api")
    assert target["simulated"] is False
    review = _step(body, "review_finding")
    assert review["state"] == "done"
    assert "open it in the provider" in review["detail"]
    assert review["action"]["kind"] == "review"
    assert review["action"]["label"] == "Open in the provider"
    assert review["action"]["href"] == target["href"]


def test_enterprise_host_deep_link_comes_from_the_adapter(live_client) -> None:
    cid = _add(live_client, "gh:corp", base_url="https://ghe.example.com")
    live_client.portal.call(_attempt, cid, "ok")
    live_client.portal.call(_repo, cid, "svc", ["license"], ["license"])
    assert _first_run(live_client)["target"]["href"].startswith("https://ghe.example.com/corp/svc")


def test_writable_connection_offers_the_preview_not_a_write(live_client) -> None:
    cid = _add(live_client, "gh:acme", writable=True)
    live_client.portal.call(_attempt, cid, "ok")
    live_client.portal.call(_repo, cid, "api", ["license"], ["license"])
    body = _first_run(live_client)
    target = body["target"]
    assert target["action"] == "preview"
    assert target["href"] == f"/repos/{cid}/api#check-license"
    assert _step(body, "review_finding")["action"]["label"] == "Review the fix"


def test_report_only_check_offers_guidance(live_client) -> None:
    cid = _add(live_client, "gh:acme", writable=True)
    live_client.portal.call(_attempt, cid, "ok")
    live_client.portal.call(_repo, cid, "api", ["readme"], ["readme"])
    body = _first_run(live_client)
    target = body["target"]
    assert target["action"] == "guidance"
    assert target["href"] == "/catalog#check-readme"
    # The button names what it opens: the check's guidance, not "the finding".
    assert _step(body, "review_finding")["action"]["label"] == "Read the guidance"


def test_most_severe_failure_is_chosen(live_client) -> None:
    cid = _add(live_client, "gh:acme", writable=True)
    live_client.portal.call(_attempt, cid, "ok")
    # license comes first in catalog order; readme is made more severe and must win.
    live_client.portal.call(_repo, cid, "api", ["license", "readme"], ["license", "readme"])
    live_client.portal.call(_severity, "readme", Severity.high)
    assert _first_run(live_client)["target"]["check_id"] == "readme"


def test_disabled_and_suppressed_checks_are_skipped(live_client) -> None:
    cid = _add(live_client, "gh:acme", writable=True)
    live_client.portal.call(_attempt, cid, "ok")
    live_client.portal.call(_repo, cid, "api", ["license"], ["license"])
    live_client.portal.call(_disable, "license")
    body = _first_run(live_client)
    assert body["target"] is None
    review = _step(body, "review_finding")
    assert review["state"] == "done"
    assert review["detail"] == "No failing checks on the synced connections."


def test_clean_fleet_completes_the_guide_in_protected_mode(live_client, monkeypatch) -> None:
    cid = _add(live_client, "gh:acme")
    live_client.portal.call(_attempt, cid, "ok")
    live_client.portal.call(_repo, cid, "api", [], ["license"])
    with _protect(monkeypatch) as protected:
        body = protected.get("/api/v1/first-run", headers=_ALICE).json()
    assert body["target"] is None
    assert body["complete"] is True


def test_same_named_repos_stay_attributed_to_their_connection(live_client) -> None:
    a = _add(live_client, "gh:alpha", writable=True)
    b = _add(live_client, "gh:beta", writable=True)
    for cid in (a, b):
        live_client.portal.call(_attempt, cid, "ok")
    live_client.portal.call(_repo, a, "api", [], ["license"])
    live_client.portal.call(_repo, b, "api", ["license"], ["license"])
    target = _first_run(live_client)["target"]
    assert (target["connection_id"], target["repo_id"]) == (b, "api")
    assert target["href"] == f"/repos/{b}/api#check-license"


def test_unsynced_connection_is_never_a_target(live_client) -> None:
    cid = _add(live_client, "gh:acme")
    # Cached rows without a recorded successful sync: the step must not claim a finding.
    live_client.portal.call(_repo, cid, "api", ["license"], ["license"])
    body = _first_run(live_client)
    assert body["target"] is None
    assert _step(body, "review_finding")["state"] == "todo"


def test_unreadable_credential_is_not_a_target(live_client) -> None:
    cid = _add(live_client, "gh:acme")
    live_client.portal.call(_attempt, cid, "ok")
    live_client.portal.call(_repo, cid, "api", ["license"], ["license"])

    async def _corrupt() -> None:
        async with get_sessionmaker()() as s:
            row = await s.get(ConnectionRow, cid)
            assert row is not None
            row.credential_ciphertext = b"not-a-fernet-token"
            await s.commit()

    live_client.portal.call(_corrupt)
    body = _first_run(live_client)
    assert body["target"] is None
    review = _step(body, "review_finding")
    assert review["state"] == "todo"
    assert "credential is unavailable" in review["detail"]


def test_isolated_instance_is_not_reported_clean(live_client, monkeypatch) -> None:
    cid = _add(live_client, "gh:acme")
    live_client.portal.call(_attempt, cid, "ok")
    live_client.portal.call(_repo, cid, "api", ["license"], ["license"])
    monkeypatch.setenv("HANGAR_ISOLATE_PROVIDERS", "true")
    set_settings(Settings())
    body = _first_run(live_client)
    assert body["target"] is None
    review = _step(body, "review_finding")
    assert review["state"] == "todo"
    assert "isolated" in review["detail"]


def test_first_run_makes_no_provider_request(live_client) -> None:
    cid = _add(live_client, "gh:acme", writable=True)
    live_client.portal.call(_attempt, cid, "ok")
    live_client.portal.call(_repo, cid, "api", ["license"], ["license"])
    with respx.mock(assert_all_called=False) as router:
        outbound = router.route().mock(return_value=httpx.Response(599))
        _first_run(live_client)
        assert outbound.calls.call_count == 0


# --------------------------------------------------------------------- demo


def test_demo_instance_targets_a_simulated_finding(client) -> None:
    body = _first_run(client)
    assert body["demo"]["fixture_connections"] == 3
    assert body["demo"]["live_connections"] == 0
    assert body["demo"]["seeding_enabled"] is True
    assert body["demo"]["mixed"] is False
    target = body["target"]
    assert target is not None and target["simulated"] is True
    review = _step(body, "review_finding")
    assert review["state"] == "done" and review["detail"].startswith("Demo: ")
    # The demo never claims a live connection or a sync.
    assert _step(body, "connect")["state"] == "todo"
    assert _step(body, "first_sync")["state"] == "todo"


def test_mixed_instance_is_reported_and_targets_live_only(client) -> None:
    cid = _add(client, "gh:acme")
    body = _first_run(client)
    assert body["demo"]["mixed"] is True
    assert body["demo"]["live_connections"] == 1
    # The live connection has not synced: no fixture is offered in its place.
    assert body["target"] is None
    client.portal.call(_attempt, cid, "ok")
    client.portal.call(_repo, cid, "api", ["license"], ["license"])
    target = _first_run(client)["target"]
    assert target["connection_id"] == cid and target["simulated"] is False
