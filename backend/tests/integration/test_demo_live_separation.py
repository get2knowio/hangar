"""Demo and live credentials stay separate (spec 003 FR-015/FR-018/FR-019/FR-022; #205)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from hangar.config import Settings, get_settings, set_settings
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import ConnectionRow
from hangar.providers.demo import DemoProvider
from hangar.providers.registry import provider_for

TOKEN = "ghp_liveTokenValueForSeparationTests0123456789"
LABS_REPO = "scorecard-exp"


def _run(coro):
    import asyncio

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _row(cid: str) -> ConnectionRow:
    async with get_sessionmaker()() as s:
        row = await s.get(ConnectionRow, cid)
        assert row is not None
        return row


def test_read_only_connection_without_credential_is_rejected(client: TestClient) -> None:
    """#205 regression: it used to be accepted and served by the demo simulator."""
    r = client.post(
        "/api/v1/providers",
        json={
            "provider_type": "github",
            "label": "gh:nocred-ro",
            "scope": "org · 1 repos",
        },
    )
    assert r.status_code == 400, r.text
    assert "requires a credential" in r.json()["detail"]
    cards = client.get("/api/v1/providers").json()["connections"]
    assert all(c["label"] != "gh:nocred-ro" for c in cards)


def test_seeded_demo_fixtures_are_labeled_and_simulated(client: TestClient) -> None:
    cards = {c["id"]: c for c in client.get("/api/v1/providers").json()["connections"]}
    for cid in ("gh-main", "gh-labs", "gitea"):
        assert cards[cid]["demo"] is True
        assert cards[cid]["credential_status"] == "demo"
        assert isinstance(provider_for(_run(_row(cid)).to_domain()), DemoProvider)
    # The demo data path still works end to end.
    assert client.get("/api/v1/fleet/overview").status_code == 200


def test_live_connection_is_never_simulated(client: TestClient) -> None:
    r = client.post(
        "/api/v1/providers",
        json={
            "provider_type": "github",
            "label": "gh:live",
            "scope": "org · 0 repos",
            "credential": TOKEN,
        },
    )
    assert r.status_code == 201
    card = r.json()
    assert card["demo"] is False and card["credential_status"] == "ok"
    assert not isinstance(provider_for(_run(_row(card["id"])).to_domain()), DemoProvider)


def test_demo_fixture_cannot_take_a_live_credential(client: TestClient) -> None:
    r = client.put("/api/v1/providers/gh-main/credential", json={"credential": TOKEN})
    assert r.status_code == 400
    assert "demo" in r.json()["detail"]


def test_credential_cannot_be_reused_from_a_demo_fixture(client: TestClient) -> None:
    r = client.post(
        "/api/v1/providers",
        json={
            "provider_type": "github",
            "label": "gh:reuse",
            "scope": "s",
            "copy_credential_from": "gh-main",
        },
    )
    assert r.status_code == 400


def test_live_row_without_credential_fails_closed(client: TestClient) -> None:
    """A legacy live row with no credential (not backfilled) refuses instead of simulating."""

    async def _make() -> None:
        async with get_sessionmaker()() as s:
            row = await s.get(ConnectionRow, "gh-labs")
            assert row is not None
            row.is_demo = False
            await s.commit()

    _run(_make())
    card = next(
        c for c in client.get("/api/v1/providers").json()["connections"] if c["id"] == "gh-labs"
    )
    assert card["credential_status"] == "missing"
    repo = client.get("/api/v1/fleet/overview").json()
    assert repo  # reads keep serving cached snapshots
    r = client.get("/api/v1/providers/gh-labs/repos")
    assert r.status_code == 409
    assert "no stored credential" in r.json()["detail"]


def test_no_encryption_key_refuses_storage_with_409(monkeypatch, client: TestClient) -> None:
    get_settings().secret_key = None
    r = client.post(
        "/api/v1/providers",
        json={
            "provider_type": "github",
            "label": "gh:nokey",
            "scope": "s",
            "credential": TOKEN,
        },
    )
    assert r.status_code == 409
    assert "HANGAR_SECRET_KEY" in r.json()["detail"]
    assert TOKEN not in r.text
    cards = client.get("/api/v1/providers").json()["connections"]
    assert all(c["label"] != "gh:nokey" for c in cards), "nothing may be stored without a key"


def test_unreadable_credential_is_named_and_refused(client: TestClient) -> None:
    r = client.post(
        "/api/v1/providers",
        json={
            "provider_type": "github",
            "label": "gh:rot",
            "scope": "s",
            "credential": TOKEN,
        },
    )
    cid = r.json()["id"]
    from cryptography.fernet import Fernet

    get_settings().secret_key = Fernet.generate_key().decode()  # key lost / replaced
    card = next(c for c in client.get("/api/v1/providers").json()["connections"] if c["id"] == cid)
    assert card["credential_status"] == "unreadable"
    r = client.get(f"/api/v1/providers/{cid}/repos")
    assert r.status_code == 409
    assert "HANGAR_SECRET_KEY_PREVIOUS" in r.json()["detail"]
    posture = client.get("/api/v1/access").json()
    assert posture["credentials"]["unreadable"] == 1
    assert any(w["code"] == "unreadable-credentials" for w in posture["warnings"])


def test_sync_of_unreadable_connection_is_safe(client: TestClient) -> None:
    from cryptography.fernet import Fernet

    from hangar.services.sync import SyncService

    cid = client.post(
        "/api/v1/providers",
        json={
            "provider_type": "github",
            "label": "gh:sync-rot",
            "scope": "s",
            "credential": TOKEN,
        },
    ).json()["id"]
    get_settings().secret_key = Fernet.generate_key().decode()
    assert _run(SyncService().sync_connection(cid)) == 0


def test_database_file_holds_no_plaintext_credential(tmp_path: Path, client: TestClient) -> None:
    client.post(
        "/api/v1/providers",
        json={
            "provider_type": "github",
            "label": "gh:disk",
            "scope": "s",
            "credential": TOKEN,
            "webhook_secret": "disk-webhook-secret-value",
        },
    )
    db = Path(get_settings().database_url.split("///", 1)[1])
    raw = db.read_bytes()
    assert TOKEN.encode() not in raw
    assert b"disk-webhook-secret-value" not in raw


def test_bulk_remediation_reports_credential_failure_per_target(client: TestClient) -> None:
    async def _make() -> None:
        async with get_sessionmaker()() as s:
            row = (
                await s.execute(select(ConnectionRow).where(ConnectionRow.id == "gh-labs"))
            ).scalar_one()
            row.is_demo = False
            await s.commit()

    _run(_make())
    r = client.post(
        "/api/v1/checks/license/bulk-plans",
        json={
            "targets": [
                {"connection_id": "gh-labs", "repo_id": LABS_REPO},
                {"connection_id": "gh-main", "repo_id": "hangar"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    results = {t["connection_id"]: t for t in r.json()["targets"]}
    # Spec 011: the credential failure is the target's exclusion reason; the other target
    # is unaffected.
    assert results["gh-labs"]["exclusion_reason"] == "credential_unavailable"
    assert "credential" in results["gh-labs"]["detail"]
    assert results["gh-main"]["disposition"] == "included"


@pytest.fixture(autouse=True)
def _restore_settings():
    yield
    set_settings(Settings())
