"""Replacement, revocation and unreadable ciphertext (spec 003 US4, FR-017/FR-020/FR-021)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from hangar.config import Settings, get_settings, set_settings
from hangar.persistence import crypto
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import ConnectionRow, GitHubAppRegistration
from hangar.persistence.rotation import rotate_stored_secrets

TOKEN = "ghp_lifecycleTokenValue0123456789abcdefABC"
NEW_TOKEN = "ghp_lifecycleReplacementToken0123456789xyz"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture(autouse=True)
def _restore():
    yield
    set_settings(Settings())


def _add(client: TestClient, **extra: object) -> str:
    body = {"provider_type": "github", "label": "gh:life", "scope": "s", "credential": TOKEN}
    body.update(extra)
    r = client.post("/api/v1/providers", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _ciphertexts(cid: str) -> tuple[bytes | None, bytes | None]:
    async with get_sessionmaker()() as s:
        row = await s.get(ConnectionRow, cid)
        assert row is not None
        return row.credential_ciphertext, row.webhook_secret_ciphertext


def test_replace_credential_and_webhook_secret(client: TestClient) -> None:
    cid = _add(client, webhook_secret="hook-secret-one")
    r = client.put(
        f"/api/v1/providers/{cid}/credential",
        json={"credential": NEW_TOKEN, "webhook_secret": "hook-secret-two"},
    )
    assert r.status_code == 200, r.text
    assert NEW_TOKEN not in r.text and "hook-secret-two" not in r.text
    assert r.json()["credential_status"] == "ok"
    cred, hook = _run(_ciphertexts(cid))
    assert cred is not None and hook is not None
    assert crypto.decrypt(cred) == NEW_TOKEN
    assert crypto.decrypt(hook) == "hook-secret-two"


def test_clear_per_connection_webhook_secret(client: TestClient) -> None:
    cid = _add(client, webhook_secret="hook-secret-one")
    r = client.put(f"/api/v1/providers/{cid}/credential", json={"clear_webhook_secret": True})
    assert r.status_code == 200
    _cred, hook = _run(_ciphertexts(cid))
    assert hook is None


def test_replace_requires_something_and_a_known_connection(client: TestClient) -> None:
    cid = _add(client)
    assert client.put(f"/api/v1/providers/{cid}/credential", json={}).status_code == 400
    assert (
        client.put("/api/v1/providers/nope/credential", json={"credential": "x" * 20}).status_code
        == 404
    )


def test_replace_without_key_writes_nothing(client: TestClient) -> None:
    cid = _add(client)
    before = _run(_ciphertexts(cid))
    get_settings().secret_key = None
    r = client.put(f"/api/v1/providers/{cid}/credential", json={"credential": NEW_TOKEN})
    assert r.status_code == 409
    assert _run(_ciphertexts(cid)) == before


def test_key_rotation_reencrypts_every_column(client: TestClient) -> None:
    cid = _add(client, webhook_secret="hook-secret-rot")

    async def _app_reg() -> None:
        async with get_sessionmaker()() as s:
            s.add(
                GitHubAppRegistration(
                    base_url="https://github.com",
                    app_id="1",
                    slug="hangar-x",
                    private_key_ciphertext=crypto.encrypt("-----PEM-----"),
                    webhook_secret_ciphertext=crypto.encrypt("app-hook-secret"),
                    client_secret_ciphertext=crypto.encrypt("app-client-secret"),
                )
            )
            await s.commit()

    _run(_app_reg())
    old_key = get_settings().secret_key
    new_key = Fernet.generate_key().decode()
    get_settings().secret_key = new_key
    get_settings().secret_key_previous = old_key

    async def _rotate():
        async with get_sessionmaker()() as s:
            return await rotate_stored_secrets(s)

    result = _run(_rotate())
    assert result is not None and result.rotated == 5 and result.unreadable == 0

    # The old key is no longer needed: everything decrypts with the new key alone.
    get_settings().secret_key_previous = None
    cred, hook = _run(_ciphertexts(cid))
    assert cred is not None and hook is not None
    assert crypto.decrypt(cred) == TOKEN
    assert crypto.decrypt(hook) == "hook-secret-rot"

    async def _reg_plain() -> list[str]:
        async with get_sessionmaker()() as s:
            from sqlalchemy import select

            reg = (await s.execute(select(GitHubAppRegistration))).scalar_one()
            return [
                crypto.decrypt(c)
                for c in (
                    reg.private_key_ciphertext,
                    reg.webhook_secret_ciphertext,
                    reg.client_secret_ciphertext,
                )
                if c is not None
            ]

    assert _run(_reg_plain()) == ["-----PEM-----", "app-hook-secret", "app-client-secret"]


def test_rotation_counts_unreadable_and_leaves_it(client: TestClient) -> None:
    cid = _add(client)
    get_settings().secret_key = Fernet.generate_key().decode()
    get_settings().secret_key_previous = Fernet.generate_key().decode()  # wrong previous key

    async def _rotate():
        async with get_sessionmaker()() as s:
            return await rotate_stored_secrets(s)

    before = _run(_ciphertexts(cid))
    result = _run(_rotate())
    assert result is not None and result.unreadable == 1
    assert _run(_ciphertexts(cid)) == before


def test_previous_key_decrypts_during_rotation(client: TestClient) -> None:
    cid = _add(client)
    old_key = get_settings().secret_key
    get_settings().secret_key = Fernet.generate_key().decode()
    get_settings().secret_key_previous = old_key
    card = next(c for c in client.get("/api/v1/providers").json()["connections"] if c["id"] == cid)
    assert card["credential_status"] == "ok"


def test_startup_runs_rotation(monkeypatch) -> None:
    """Wired into the app lifespan: a restart with a previous key re-encrypts."""
    from hangar.main import create_app

    with TestClient(create_app()) as c:
        cid = _add(c)
    old_key = get_settings().secret_key
    new_key = Fernet.generate_key().decode()
    monkeypatch.setenv("HANGAR_SECRET_KEY", new_key)
    monkeypatch.setenv("HANGAR_SECRET_KEY_PREVIOUS", str(old_key))
    set_settings(Settings())
    with TestClient(create_app()):
        pass
    get_settings().secret_key_previous = None
    cred, _hook = _run(_ciphertexts(cid))
    assert cred is not None and crypto.decrypt(cred) == TOKEN


def test_unreadable_webhook_secret_refuses_without_global_fallback(client: TestClient) -> None:
    cid = _add(client, webhook_secret="per-conn-hook")
    get_settings().webhook_secret = "global-secret"
    get_settings().secret_key = (
        Fernet.generate_key().decode()
    )  # per-connection secret now unreadable
    body = b"{}"
    sig = "sha256=" + hmac.new(b"global-secret", body, hashlib.sha256).hexdigest()
    r = client.post(
        f"/api/v1/webhooks/{cid}",
        content=body,
        headers={"X-Hub-Signature-256": sig, "X-GitHub-Event": "push"},
    )
    assert r.status_code == 503
    assert r.json()["reason"] == "webhook secret unreadable"


def test_blank_credential_is_refused_and_nothing_stored(client: TestClient) -> None:
    """A whitespace-only credential is no credential (review fix, #205)."""
    r = client.post(
        "/api/v1/providers",
        json={"provider_type": "github", "label": "gh:blank", "scope": "s", "credential": "   "},
    )
    assert r.status_code == 400, r.text
    labels = [c["label"] for c in client.get("/api/v1/providers").json()["connections"]]
    assert "gh:blank" not in labels


def test_replacement_log_names_the_actor_not_the_secret(client: TestClient) -> None:
    """The credential change is attributed to the operator identity; the value never logs."""
    from structlog.testing import capture_logs

    cid = _add(client)
    with capture_logs() as logs:
        r = client.put(f"/api/v1/providers/{cid}/credential", json={"credential": NEW_TOKEN})
    assert r.status_code == 200
    events = [e for e in logs if e["event"] == "connection.credential_replaced"]
    assert events and events[0]["actor"]
    assert NEW_TOKEN not in repr(logs)
