"""A GitHub App registration written by an earlier release survives the upgrade (#25 / owner
report: an upgraded install "forgot" its App and GitHub refused to create a second one with
the same name).

The seeded release fixtures carry ``github_app_registrations`` empty, so no upgrade rehearsal
ever proved a registration is carried. These tests write one into each release's database the
way that release's manifest flow did (base_url = the browser host, Fernet ciphertext under the
release's key), upgrade to head, and require the one-click flow to *reuse* it — straight to the
install page, never a second manifest.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hangar.config import Settings, set_settings
from hangar.persistence.crypto import encrypt
from tests.recovery_helpers import load_fixture, use_database

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
RELEASES = ["v0_3_11_seeded.sql", "v0_4_0_seeded.sql", "v0_5_0_seeded.sql"]
LIVE_HOST = "https://github.rehearsal.invalid"


def _seed_registration(db: Path) -> None:
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO github_app_registrations (base_url, app_id, slug, client_id, "
        "private_key_ciphertext, webhook_secret_ciphertext, client_secret_ciphertext, "
        "created_at) VALUES (?, ?, ?, ?, ?, NULL, NULL, '2026-07-01 00:00:00')",
        (LIVE_HOST, "4471", "hangar-old", "Iv1.old", encrypt("-----BEGIN KEY-----")),
    )
    conn.execute("UPDATE connections SET app_id = '4471' WHERE id = 'gh-rehearsal-org'")
    conn.commit()
    conn.close()


@pytest.mark.parametrize("fixture", RELEASES)
def test_upgrade_keeps_the_app_registration_and_the_flow_reuses_it(
    fixture: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = load_fixture(tmp_path / "data" / "hangar.db", FIXTURES / fixture)
    use_database(
        monkeypatch,
        db,
        HANGAR_SESSION_COOKIE_SECURE="false",
        HANGAR_BASE_URL="http://testserver",
    )
    _seed_registration(db)
    set_settings(Settings())
    from hangar.main import create_app

    with TestClient(create_app()) as client:
        regs = client.get("/api/v1/providers").json()["app_registrations"]
        assert [(r["base_url"], r["slug"], r["app_id"]) for r in regs] == [
            (LIVE_HOST, "hangar-old", "4471")
        ]
        resp = client.get(
            "/api/v1/providers/github/app/new",
            params={"base_url": LIVE_HOST + "/"},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert resp.headers["location"].startswith(
            f"{LIVE_HOST}/github-apps/hangar-old/installations/new?state="
        )
