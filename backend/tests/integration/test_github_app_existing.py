"""One-click connect when a GitHub App already exists on GitHub (owner report, 0.5.1).

GitHub App names are unique across a GitHub host. An install whose database was wiped (or that
forgot its App when the last connection was removed) leaves its App on GitHub; the old fixed
default name ``Hangar (<host>)`` then made the next install's manifest a guaranteed refusal, and
Hangar offered no way to adopt the App that was already there. Covered here, against a stubbed
GitHub (respx) with a real RSA key so the App-JWT signing runs for real:

- the preflight: the proposed name, the anonymous ``GET /apps/{slug}`` probe (200 → a public App
  exists; 404 → inconclusive, never "available"), the legacy-name probe, GHES URLs;
- the manifest name: stable per instance, within GitHub's 34-character limit, overridable;
- the flow refuses to start without a usable key (an App created then would be orphaned);
- "Use an existing Hangar App": key verification via ``GET /app``, permission gaps, encrypted
  storage, and the continuation through the ordinary install return.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

import hangar.api  # noqa: F401 — load the API package first (it imports app_flow)
from hangar.config import Settings, set_settings
from hangar.persistence.crypto import decrypt
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import GitHubAppRegistration
from hangar.persistence.repositories import get_app_registration
from hangar.providers.github.app_flow import (
    APP_NAME_MAX,
    app_slug_for,
    default_app_name,
    legacy_app_name,
    missing_permissions,
)
from hangar.providers.github.permissions import manifest_permissions
from tests.integration import test_github_app_flow as flow

# The App-flow module's fixtures (a TestClient whose session cookie rides plain http, and a
# real RSA key) and helpers, reused rather than duplicated.
gh_client = flow.gh_client
app_pem = flow.app_pem
_connected_id = flow._connected_id
_manifest_from_form = flow._manifest_from_form
_state_from = flow._state_from
_stub_installation = flow._stub_installation

API = "https://api.github.com"
PREFLIGHT = "/api/v1/providers/github/app/preflight"
EXISTING = "/api/v1/providers/github/app/existing"


def _app_body(
    *,
    app_id: int = 4471,
    slug: str = "hangar-testserver",
    owner: str = "paul",
    owner_type: str = "User",
    permissions: dict[str, str] | None = None,
) -> dict:
    return {
        "id": app_id,
        "slug": slug,
        "name": "Hangar (testserver)",
        "client_id": "Iv23.abc",
        "owner": {"login": owner, "type": owner_type},
        "html_url": f"https://github.com/apps/{slug}",
        "permissions": manifest_permissions(False) if permissions is None else permissions,
    }


def _registration(base_url: str) -> GitHubAppRegistration | None:
    import asyncio

    async def go() -> GitHubAppRegistration | None:
        async with get_sessionmaker()() as s:
            return await get_app_registration(s, base_url)

    return asyncio.run(go())


# --------------------------------------------------------------------------- naming (unit)


def test_default_name_is_stable_short_and_instance_specific() -> None:
    a = default_app_name("http://hangar.lan:8000", "https://github.com", "key-one")
    assert a == default_app_name("http://hangar.lan:8000", "https://github.com", "key-one")
    assert a.startswith("Hangar (hangar.lan) ") and len(a.rsplit(" ", 1)[1]) == 6
    # A reinstall with a fresh key, or another GitHub host, proposes a different name.
    assert a != default_app_name("http://hangar.lan:8000", "https://github.com", "key-two")
    assert a != default_app_name("http://hangar.lan:8000", "https://ghe.example.com", "key-one")
    # It never collides with the fixed pre-0.5.2 name.
    assert a != legacy_app_name("http://hangar.lan:8000")


def test_default_name_fits_githubs_limit_for_long_hosts() -> None:
    name = default_app_name(
        "https://hangar.services.home.example.internal", "https://github.com", "k"
    )
    assert len(name) <= APP_NAME_MAX
    assert name.startswith("Hangar (hangar.services.ho") and ".)" not in name


def test_slug_prediction_follows_githubs_rule() -> None:
    assert app_slug_for("Hangar (hangar.lan:8000)") == "hangar-hangar-lan-8000"
    assert app_slug_for("Hangar (hangar.lan) 3f9a1c") == "hangar-hangar-lan-3f9a1c"


def test_missing_permissions_reports_reads_and_writes_separately() -> None:
    granted = dict(manifest_permissions(False))
    granted.pop("actions")
    gaps = {
        (m.permission, m.needed, m.granted, m.for_writes)
        for m in missing_permissions(granted, True)
    }
    assert ("actions", "read", None, False) in gaps
    assert ("administration", "write", "read", True) in gaps
    assert ("contents", "write", "read", True) in gaps
    assert ("pull_requests", "write", "read", True) in gaps
    # Read-only asks only for the read set; a write grant satisfies a read need.
    assert missing_permissions(manifest_permissions(True), False) == []


# --------------------------------------------------------------------------- preflight


def test_preflight_flags_a_public_app_with_the_name(gh_client: TestClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(url__regex=rf"{API}/apps/hangar-testserver-[0-9a-f]{{6}}").mock(
            return_value=httpx.Response(
                200, json={"id": 9, "html_url": "https://github.com/apps/x"}
            )
        )
        router.get(f"{API}/apps/hangar-testserver").mock(return_value=httpx.Response(404))
        body = gh_client.get(PREFLIGHT).json()

    assert body["base_url"] == "https://github.com"
    assert body["app_name"].startswith("Hangar (testserver) ")
    assert body["name_check"]["status"] == "public_app_exists"
    assert body["name_check"]["app_url"] == "https://github.com/apps/x"
    assert body["name_check"]["slug"] == app_slug_for(body["app_name"])
    # The legacy name 404s: inconclusive, never reported as free.
    assert body["legacy_name_check"] == {
        "name": "Hangar (testserver)",
        "slug": "hangar-testserver",
        "status": "no_public_app",
        "app_url": None,
    }
    assert body["registration"] is None
    assert body["can_store"] is True
    assert body["apps_settings_url"] == "https://github.com/settings/apps"


def test_preflight_names_the_leftover_app_of_an_earlier_install(gh_client: TestClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(url__regex=rf"{API}/apps/hangar-testserver-.+").mock(
            return_value=httpx.Response(404)
        )
        router.get(f"{API}/apps/hangar-testserver").mock(
            return_value=httpx.Response(
                200, json={"id": 4471, "html_url": "https://github.com/apps/hangar-testserver"}
            )
        )
        body = gh_client.get(PREFLIGHT).json()
    assert body["name_check"]["status"] == "no_public_app"
    assert body["legacy_name_check"]["status"] == "public_app_exists"


def test_preflight_is_unchecked_when_github_cannot_be_asked(gh_client: TestClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(url__regex=rf"{API}/apps/.+").mock(side_effect=httpx.ConnectError("down"))
        body = gh_client.get(PREFLIGHT, params={"name": "My Hangar"}).json()
    assert body["app_name"] == "My Hangar"
    assert body["name_check"] == {
        "name": "My Hangar",
        "slug": "my-hangar",
        "status": "unchecked",
        "app_url": None,
    }
    assert body["legacy_name_check"]["status"] == "unchecked"


def test_preflight_uses_the_enterprise_api(gh_client: TestClient) -> None:
    with respx.mock(assert_all_called=True) as router:
        probe = router.get(url__regex=r"https://ghe\.example\.com/api/v3/apps/.+").mock(
            return_value=httpx.Response(404)
        )
        body = gh_client.get(PREFLIGHT, params={"base_url": "https://ghe.example.com/"}).json()
    assert probe.call_count == 2
    assert body["base_url"] == "https://ghe.example.com"
    assert body["apps_settings_url"] == "https://ghe.example.com/settings/apps"


def test_preflight_rejects_an_unusable_name(gh_client: TestClient) -> None:
    assert gh_client.get(PREFLIGHT, params={"name": "x" * 35}).status_code == 400
    assert gh_client.get(PREFLIGHT, params={"name": " () "}).status_code == 400


# --------------------------------------------------------------------------- /new naming


def test_manifest_carries_the_previewed_name(gh_client: TestClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(url__regex=rf"{API}/apps/.+").mock(return_value=httpx.Response(404))
        previewed = gh_client.get(PREFLIGHT).json()["app_name"]
    r = gh_client.get("/api/v1/providers/github/app/new", follow_redirects=False)
    assert _manifest_from_form(r.text)["name"] == previewed
    r = gh_client.get(
        "/api/v1/providers/github/app/new",
        params={"name": "  Hangar   homelab "},
        follow_redirects=False,
    )
    assert _manifest_from_form(r.text)["name"] == "Hangar homelab"


def test_new_refuses_before_github_when_nothing_can_be_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a key the App would be created on GitHub and then orphaned on the way back."""
    monkeypatch.setenv("HANGAR_SESSION_COOKIE_SECURE", "false")
    monkeypatch.delenv("HANGAR_SECRET_KEY", raising=False)
    set_settings(Settings())
    from hangar.main import create_app

    with TestClient(create_app()) as c:
        r = c.get("/api/v1/providers/github/app/new", follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/providers?connect_error=cannot_store"
        refused = c.post(EXISTING, json={"app": "1", "private_key": "x"})
        assert refused.status_code == 409


# --------------------------------------------------------------------------- use existing


def test_existing_app_is_verified_stored_and_continues_to_install(
    gh_client: TestClient, app_pem: str
) -> None:
    with respx.mock(assert_all_called=False) as router:
        get_app = router.get(f"{API}/app").mock(return_value=httpx.Response(200, json=_app_body()))
        r = gh_client.post(EXISTING, json={"app": "4471", "private_key": app_pem})
        assert r.status_code == 200, r.text
        body = r.json()
        # The App JWT was really signed with the operator's key and sent as a Bearer.
        assert get_app.calls.last.request.headers["authorization"].startswith("Bearer ")

        assert body["app_id"] == "4471" and body["slug"] == "hangar-testserver"
        assert body["owner"] == "paul"
        assert body["missing_permissions"] == []
        assert body["replaced_key"] is False
        assert body["settings_url"] == "https://github.com/settings/apps/hangar-testserver"
        assert body["expected_setup_url"] == (
            "http://testserver/api/v1/providers/github/app/installed"
        )
        assert body["install_url"].startswith(
            "https://github.com/apps/hangar-testserver/installations/new?state="
        )

        reg = _registration("https://github.com")
        assert reg is not None and reg.app_id == "4471" and reg.client_id == "Iv23.abc"
        assert app_pem.encode() not in reg.private_key_ciphertext  # encrypted at rest
        assert decrypt(reg.private_key_ciphertext).strip() == app_pem.strip()

        # The listing now surfaces it like any registration (no secret in the read).
        listing = gh_client.get("/api/v1/providers")
        assert [a["slug"] for a in listing.json()["app_registrations"]] == ["hangar-testserver"]
        assert "PRIVATE KEY" not in listing.text

        # GitHub's install return completes the connection exactly like the reuse branch.
        state = _state_from(body["install_url"])
        _stub_installation(router, API, 77, selection="all", owner="paul")
        done = gh_client.get(
            "/api/v1/providers/github/app/installed",
            params={"installation_id": 77, "setup_action": "install", "state": state},
            follow_redirects=False,
        )
    conn_id = _connected_id(done)
    card = next(
        c for c in gh_client.get("/api/v1/providers").json()["connections"] if c["id"] == conn_id
    )
    assert card["auth_mode"] == "GitHub App" and card["writes"] is False

    # And a later one-click connect reuses it: straight to install, no new manifest.
    again = gh_client.get("/api/v1/providers/github/app/new", follow_redirects=False)
    assert again.status_code == 303
    assert "/apps/hangar-testserver/installations/new" in again.headers["location"]


def test_existing_org_app_reports_what_it_lacks(gh_client: TestClient, app_pem: str) -> None:
    perms = dict(manifest_permissions(False))
    perms.pop("members")
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(
            return_value=httpx.Response(
                200,
                json=_app_body(owner="get2knowio", owner_type="Organization", permissions=perms),
            )
        )
        r = gh_client.post(EXISTING, json={"app": "4471", "private_key": app_pem, "writable": True})
    body = r.json()
    assert r.status_code == 200, body
    assert body["settings_url"] == (
        "https://github.com/organizations/get2knowio/settings/apps/hangar-testserver"
    )
    gaps = {m["permission"]: m for m in body["missing_permissions"]}
    assert gaps["members"] == {
        "permission": "members",
        "needed": "read",
        "granted": None,
        "for_writes": False,
    }
    assert {p for p, m in gaps.items() if m["for_writes"]} == {
        "administration",
        "contents",
        "pull_requests",
    }


def test_existing_public_app_by_slug(gh_client: TestClient, app_pem: str) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/apps/hangar-testserver").mock(
            return_value=httpx.Response(200, json={"id": 4471, "slug": "hangar-testserver"})
        )
        router.get(f"{API}/app").mock(return_value=httpx.Response(200, json=_app_body()))
        r = gh_client.post(EXISTING, json={"app": "Hangar-TestServer", "private_key": app_pem})
    assert r.status_code == 200, r.text
    assert r.json()["app_id"] == "4471"


def test_existing_private_slug_asks_for_the_app_id(gh_client: TestClient, app_pem: str) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/apps/hangar-testserver").mock(return_value=httpx.Response(404))
        r = gh_client.post(EXISTING, json={"app": "hangar-testserver", "private_key": app_pem})
    assert r.status_code == 404
    assert "App ID" in r.json()["detail"]
    assert _registration("https://github.com") is None


def test_existing_refuses_a_key_github_rejects(gh_client: TestClient, app_pem: str) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(
            return_value=httpx.Response(
                401, json={"message": "A JSON web token could not be decoded"}
            )
        )
        r = gh_client.post(EXISTING, json={"app": "4471", "private_key": app_pem})
    assert r.status_code == 400
    assert "did not accept this key" in r.json()["detail"]
    assert _registration("https://github.com") is None


def test_existing_refuses_a_key_for_a_different_app(gh_client: TestClient, app_pem: str) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(
            return_value=httpx.Response(200, json=_app_body(app_id=999, slug="someone-else"))
        )
        r = gh_client.post(EXISTING, json={"app": "4471", "private_key": app_pem})
    assert r.status_code == 400
    assert "someone-else" in r.json()["detail"]
    assert _registration("https://github.com") is None


def test_existing_refuses_text_that_is_not_a_private_key(gh_client: TestClient) -> None:
    with respx.mock(assert_all_called=True):  # nothing may reach GitHub
        r = gh_client.post(EXISTING, json={"app": "4471", "private_key": "ghp_notakey"})
    assert r.status_code == 400
    assert "PEM private key" in r.json()["detail"]


def test_existing_replaces_its_own_key_and_an_unused_registration(
    gh_client: TestClient, app_pem: str
) -> None:
    """The same App again replaces its key in place. A different App replaces the held one
    only while no connection uses it (with connections it is refused: see
    ``test_github_app_existing_hardening``)."""
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(return_value=httpx.Response(200, json=_app_body()))
        assert (
            gh_client.post(EXISTING, json={"app": "4471", "private_key": app_pem}).status_code
            == 200
        )
        # Same App again (a fresh key after the old one was deleted): replaced in place.
        again = gh_client.post(EXISTING, json={"app": "4471", "private_key": app_pem})
        assert again.status_code == 200 and again.json()["replaced_key"] is True
        # A different App for the same host, nothing using the held one: it is replaced.
        router.get(f"{API}/app").mock(
            return_value=httpx.Response(200, json=_app_body(app_id=5000, slug="other"))
        )
        other = gh_client.post(EXISTING, json={"app": "5000", "private_key": app_pem})
    assert other.status_code == 200, other.text
    assert other.json()["replaced_app"] == {"slug": "hangar-testserver", "app_id": "4471"}
    reg = _registration("https://github.com")
    assert reg is not None and reg.app_id == "5000"


def test_existing_on_ghes_uses_enterprise_urls(gh_client: TestClient, app_pem: str) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get("https://ghe.example.com/api/v3/app").mock(
            return_value=httpx.Response(200, json=_app_body())
        )
        r = gh_client.post(
            EXISTING,
            json={"app": "4471", "private_key": app_pem, "base_url": "https://ghe.example.com/"},
        )
    assert r.status_code == 200, r.text
    q = urlparse(r.json()["install_url"])
    assert (q.netloc, q.path) == (
        "ghe.example.com",
        "/github-apps/hangar-testserver/installations/new",
    )
    assert parse_qs(q.query)["state"]
    assert _registration("https://ghe.example.com") is not None
