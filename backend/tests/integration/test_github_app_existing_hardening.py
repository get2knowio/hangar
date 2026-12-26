"""Security review of "Use an existing Hangar App" (PR #300): each finding, as a regression.

The stub GitHub here behaves like the real one where it matters: ``GET /app`` and the
installation reads accept only an App JWT that the App's CURRENT key signed (the JWT is
decoded with that key's public half), so a test can tell a key that was really verified
from one that rode a token another key minted.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import select

import hangar.api  # noqa: F401 — load the API package first (it imports app_flow)
from hangar.persistence.crypto import decrypt, encrypt
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AuditRow, ConnectionRow, GitHubAppRegistration
from hangar.persistence.repositories import upsert_app_registration
from hangar.providers.github import app_flow
from hangar.providers.github.adapter import (
    app_token_store,
    github_api_base,
    github_web_base,
    same_github_host,
    validated_github_web_base,
)
from tests.integration import test_github_app_existing as ex
from tests.integration import test_github_app_flow as flow

gh_client = flow.gh_client

API = "https://api.github.com"
EXISTING = "/api/v1/providers/github/app/existing"
PREFLIGHT = "/api/v1/providers/github/app/preflight"
NEW = "/api/v1/providers/github/app/new"
INSTALLED = "/api/v1/providers/github/app/installed"


def _key() -> tuple[str, object]:
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = k.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return pem, k.public_key()


def _signed_by(accepted: list[object]) -> Callable[[httpx.Request], bool]:
    def check(request: httpx.Request) -> bool:
        token = request.headers.get("authorization", "").split(" ", 1)[-1]
        for pub in accepted:
            try:
                jwt.decode(token, pub, algorithms=["RS256"])  # type: ignore[arg-type]
                return True
            except jwt.PyJWTError:
                continue
        return False

    return check


def _honours(accepted: list[object], body: dict) -> Callable[[httpx.Request], httpx.Response]:
    """A GitHub endpoint that answers ``body`` only to a JWT one of ``accepted`` signed."""
    ok = _signed_by(accepted)

    def handler(request: httpx.Request) -> httpx.Response:
        if not ok(request):
            return httpx.Response(401, json={"message": "A JSON web token could not be decoded"})
        return httpx.Response(200, json=body)

    return handler


def _install_body(install_id: int, owner: str) -> dict:
    return {
        "id": install_id,
        "account": {"login": owner, "type": "Organization"},
        "repository_selection": "all",
        "permissions": flow.WRITABLE_PERMS,
    }


def _run(coro):  # noqa: ANN001, ANN202 — a tiny sync bridge for DB reads in sync tests
    return asyncio.run(coro)


async def _seed_registration(**fields: object) -> None:
    values: dict = {
        "base_url": "https://github.com",
        "app_id": "1",
        "slug": "gone-app",
        "client_id": None,
        "private_key_ciphertext": encrypt("not-a-real-key"),
        "webhook_secret_ciphertext": None,
        "client_secret_ciphertext": None,
    }
    values.update(fields)
    async with get_sessionmaker()() as s:
        await upsert_app_registration(s, **values)


async def _registrations() -> list[GitHubAppRegistration]:
    async with get_sessionmaker()() as s:
        return list((await s.execute(select(GitHubAppRegistration))).scalars().all())


async def _connection_keys(app_id: str) -> dict[str, str]:
    async with get_sessionmaker()() as s:
        rows = (
            (await s.execute(select(ConnectionRow).where(ConnectionRow.app_id == app_id)))
            .scalars()
            .all()
        )
        return {r.owner or r.id: decrypt(r.credential_ciphertext).strip() for r in rows}


async def _audit() -> list[AuditRow]:
    async with get_sessionmaker()() as s:
        return list((await s.execute(select(AuditRow))).scalars().all())


def _connect_org(
    client: TestClient, router: respx.MockRouter, pem: str, install_id: int, owner: str
) -> httpx.Response:
    """Adopt (or re-adopt) App 4471 with ``pem`` and complete the install for ``owner``."""
    body = client.post(EXISTING, json={"app": "4471", "private_key": pem}).json()
    state = flow._state_from(body["install_url"])
    return client.get(
        INSTALLED,
        params={"installation_id": install_id, "setup_action": "install", "state": state},
        follow_redirects=False,
    )


# ---------------------------------------------------------------- 1. the shared JWT cache


def test_a_key_is_verified_by_its_own_jwt_not_a_cached_one(gh_client: TestClient) -> None:
    """githubkit caches an App JWT per App ID for 8 minutes, process-wide. A JWT the real key
    minted must not let a different key pass verification moments later (HIGH)."""
    good, good_pub = _key()
    wrong, _ = _key()
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(side_effect=_honours([good_pub], ex._app_body()))
        assert (
            gh_client.post(EXISTING, json={"app": "4471", "private_key": good}).status_code == 200
        )
        r = gh_client.post(EXISTING, json={"app": "4471", "private_key": wrong})
    assert r.status_code == 400, r.text
    assert "did not accept this key" in r.json()["detail"]
    (reg,) = _run(_registrations())
    assert decrypt(reg.private_key_ciphertext).strip() == good.strip()  # untouched


def test_the_install_return_signs_with_the_new_key_after_a_rekey(gh_client: TestClient) -> None:
    """The /installed hop right after adoption must use the stored key, not a JWT the previous
    key left in githubkit's cache (GitHub has revoked that key by then)."""
    k1, pub1 = _key()
    k2, pub2 = _key()
    accepted = [pub1]
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(side_effect=_honours(accepted, ex._app_body()))
        router.get(f"{API}/app/installations/77").mock(
            side_effect=_honours(accepted, _install_body(77, "org-a"))
        )
        router.get(f"{API}/app/installations/78").mock(
            side_effect=_honours(accepted, _install_body(78, "org-b"))
        )
        flow._connected_id(_connect_org(gh_client, router, k1, 77, "org-a"))
        accepted[:] = [pub2]  # the operator deleted K1 on GitHub and generated K2
        done = _connect_org(gh_client, router, k2, 78, "org-b")
    flow._connected_id(done)  # not ?connect_error=installation_lookup_failed


def test_app_token_stores_are_per_key() -> None:
    k1, _ = _key()
    k2, _ = _key()
    assert app_token_store("4471", k1) is app_token_store("4471", k1 + "\n")
    assert app_token_store("4471", k1) is not app_token_store("4471", k2)
    assert app_token_store("4471", k1) is not app_token_store("4472", k1)


# ---------------------------------------------------------------- 2. 422 never echoes a key


@pytest.mark.parametrize(
    "body",
    [
        {"private_key": "PEM"},  # `app` missing: pydantic echoes the whole body as `input`
        {"app": "4471", "private_key": "PEM", "writable": "maybe"},
        {"app": "x" * 200, "private_key": "PEM"},
        {"app": "4471", "private_key": "PEM" + "A" * 17000},  # too long: the key is `input`
    ],
)
def test_validation_errors_never_echo_the_private_key(gh_client: TestClient, body: dict) -> None:
    pem, _ = _key()
    body = {k: (v.replace("PEM", pem) if isinstance(v, str) else v) for k, v in body.items()}
    r = gh_client.post(EXISTING, json=body)
    assert r.status_code == 422
    assert "PRIVATE KEY" not in r.text and "MII" not in r.text
    for error in r.json()["detail"]:
        assert set(error) <= {"type", "loc", "msg"}, error
        assert error["loc"] and error["msg"]


# ---------------------------------------------------------------- 3. an orphaned registration


def test_an_unused_registration_is_replaced_by_a_different_app(gh_client: TestClient) -> None:
    _run(_seed_registration())  # App 1, no connection uses it
    pem, pub = _key()
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(side_effect=_honours([pub], ex._app_body()))
        r = gh_client.post(EXISTING, json={"app": "4471", "private_key": pem})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["replaced_app"] == {"slug": "gone-app", "app_id": "1"}
    assert body["replaced_key"] is False
    (reg,) = _run(_registrations())
    assert (reg.app_id, reg.slug) == ("4471", "hangar-testserver")


def test_a_registration_in_use_refuses_a_different_app_naming_its_connections(
    gh_client: TestClient,
) -> None:
    k1, pub1 = _key()
    other, other_pub = _key()
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(side_effect=_honours([pub1], ex._app_body()))
        router.get(f"{API}/app/installations/77").mock(
            side_effect=_honours([pub1], _install_body(77, "org-a"))
        )
        flow._connected_id(_connect_org(gh_client, router, k1, 77, "org-a"))
        router.get(f"{API}/app").mock(
            side_effect=_honours([other_pub], ex._app_body(app_id=5000, slug="other"))
        )
        clash = gh_client.post(EXISTING, json={"app": "5000", "private_key": other})
    assert clash.status_code == 409
    assert "hangar-testserver" in clash.json()["detail"]
    assert "gh:org-a" in clash.json()["detail"]
    (reg,) = _run(_registrations())
    assert reg.app_id == "4471"


def test_new_forgets_an_unused_registration_github_no_longer_accepts(
    gh_client: TestClient,
) -> None:
    """The App was deleted on GitHub (or its key revoked) and nothing uses it: /new must not
    send the operator to install a dead App; it forgets it (audited) and offers a new one."""
    pem, _ = _key()
    _run(_seed_registration(app_id="1", slug="gone-app", private_key_ciphertext=encrypt(pem)))
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(return_value=httpx.Response(404, json={}))
        r = gh_client.get(NEW, follow_redirects=False)
    assert r.status_code == 200, r.headers.get("location")
    assert flow._manifest_from_form(r.text)["name"].startswith("Hangar (testserver) ")
    assert _run(_registrations()) == []
    (entry,) = [a for a in _run(_audit()) if a.check_label == "GitHub App forgotten"]
    assert "gone-app" in entry.result


def test_new_still_installs_an_unused_registration_github_accepts(gh_client: TestClient) -> None:
    pem, pub = _key()
    _run(
        _seed_registration(
            app_id="4471", slug="hangar-testserver", private_key_ciphertext=encrypt(pem)
        )
    )
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(side_effect=_honours([pub], ex._app_body()))
        r = gh_client.get(NEW, follow_redirects=False)
    assert r.status_code == 303
    assert "/apps/hangar-testserver/installations/new" in r.headers["location"]
    assert len(_run(_registrations())) == 1


# ---------------------------------------------------------------- 4. re-keying the same App


def test_rekeying_moves_every_connection_of_the_app_to_the_new_key(gh_client: TestClient) -> None:
    k1, pub1 = _key()
    k2, pub2 = _key()
    accepted = [pub1]
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(side_effect=_honours(accepted, ex._app_body()))
        for install_id, owner in ((77, "org-a"), (78, "org-b")):
            router.get(f"{API}/app/installations/{install_id}").mock(
                side_effect=_honours(accepted, _install_body(install_id, owner))
            )
            flow._connected_id(_connect_org(gh_client, router, k1, install_id, owner))
        accepted[:] = [pub2]
        r = gh_client.post(EXISTING, json={"app": "4471", "private_key": k2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["replaced_key"] is True
    assert sorted(body["rekeyed_connections"]) == ["gh:org-a", "gh:org-b"]
    assert _run(_connection_keys("4471")) == {"org-a": k2.strip(), "org-b": k2.strip()}
    entries = [a for a in _run(_audit()) if a.check_label == "GitHub App key replaced"]
    # The second org's adoption re-used K1 (one entry); the K2 re-key names both connections.
    assert "gh:org-a" in entries[-1].result and "gh:org-b" in entries[-1].result
    assert all("PRIVATE KEY" not in (a.result or "") for a in _run(_audit()))


def test_adoption_is_audited_without_key_material(gh_client: TestClient) -> None:
    pem, pub = _key()
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(side_effect=_honours([pub], ex._app_body()))
        assert gh_client.post(EXISTING, json={"app": "4471", "private_key": pem}).status_code == 200
    (entry,) = [a for a in _run(_audit()) if a.check_label == "GitHub App adopted"]
    assert "hangar-testserver" in entry.result and "4471" in entry.result
    assert "PRIVATE KEY" not in entry.result


# ---------------------------------------------------------------- 5. secrets kept on re-adopt


def test_readopting_the_same_app_keeps_its_stored_secrets(gh_client: TestClient) -> None:
    _run(
        _seed_registration(
            app_id="4471",
            slug="hangar-testserver",
            client_id="Iv23.abc",
            webhook_secret_ciphertext=encrypt("whsec-xxxxxxxx"),
            client_secret_ciphertext=encrypt("csec-xxxxxxxx"),
        )
    )
    pem, pub = _key()
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(side_effect=_honours([pub], ex._app_body()))
        r = gh_client.post(EXISTING, json={"app": "4471", "private_key": pem})
    assert r.status_code == 200 and r.json()["replaced_key"] is True
    (reg,) = _run(_registrations())
    assert reg.webhook_secret_ciphertext is not None
    assert reg.client_secret_ciphertext is not None
    assert decrypt(reg.webhook_secret_ciphertext) == "whsec-xxxxxxxx"
    assert decrypt(reg.client_secret_ciphertext) == "csec-xxxxxxxx"


# ---------------------------------------------------------------- 6. one spelling per host


def test_web_base_has_one_spelling_per_host() -> None:
    assert github_web_base("HTTPS://GHE.Example.com:443/") == "https://ghe.example.com"
    assert github_web_base("http://ghe.lan:80") == "http://ghe.lan"
    assert github_web_base("https://ghe.lan:8443/") == "https://ghe.lan:8443"
    assert github_web_base(None) == "https://github.com"
    assert github_web_base("https://github.com/") == "https://github.com"
    assert github_api_base("https://GitHub.com") == "https://api.github.com"
    assert github_api_base("https://Acme.GHE.com") == "https://api.acme.ghe.com"


def test_host_spelling_variants_share_one_registration(gh_client: TestClient) -> None:
    pa, pub_a = _key()
    pb, pub_b = _key()
    with respx.mock(assert_all_called=False) as router:
        router.get("https://ghe.example.com/api/v3/app").mock(
            side_effect=_honours([pub_a], ex._app_body(app_id=1, slug="a"))
        )
        r1 = gh_client.post(
            EXISTING, json={"base_url": "https://ghe.example.com", "app": "1", "private_key": pa}
        )
        assert r1.status_code == 200, r1.text
        router.get("https://ghe.example.com/api/v3/app").mock(
            side_effect=_honours([pub_b], ex._app_body(app_id=1, slug="a"))
        )
        r2 = gh_client.post(
            EXISTING,
            json={"base_url": "https://GHE.example.com:443/", "app": "1", "private_key": pb},
        )
    assert r2.status_code == 200, r2.text
    assert r2.json()["replaced_key"] is True
    assert [r.base_url for r in _run(_registrations())] == ["https://ghe.example.com"]


def test_a_registration_stored_in_an_older_spelling_is_still_found(gh_client: TestClient) -> None:
    """Rows written before the canonical spelling are compared through it, never stranded."""
    pem, pub = _key()
    _run(
        _seed_registration(
            base_url="https://GHE.example.com",
            app_id="4471",
            slug="hangar-testserver",
            private_key_ciphertext=encrypt(pem),
        )
    )
    k2, pub2 = _key()
    with respx.mock(assert_all_called=False) as router:
        router.get("https://ghe.example.com/api/v3/app").mock(
            side_effect=_honours([pub, pub2], ex._app_body())
        )
        router.get(url__regex=r"https://ghe\.example\.com/api/v3/apps/.+").mock(
            return_value=httpx.Response(404)
        )
        pre = gh_client.get(PREFLIGHT, params={"base_url": "https://ghe.example.com"})
        again = gh_client.post(
            EXISTING,
            json={"base_url": "https://ghe.example.com", "app": "4471", "private_key": k2},
        )
    assert pre.json()["registration"] == {"slug": "hangar-testserver", "app_id": "4471"}
    assert again.status_code == 200 and again.json()["replaced_key"] is True
    (reg,) = _run(_registrations())
    assert decrypt(reg.private_key_ciphertext).strip() == k2.strip()


# ---------------------------------------------------------------- 7. the host is validated


@pytest.mark.parametrize(
    "base_url",
    [
        "javascript:alert(1)",
        "ftp://ghe.example.com",
        "ghe.example.com",
        "https://user:pw@ghe.example.com",
        "https://ghe.example.com/?x=1",
        "https://ghe.example.com:notaport",
    ],
)
def test_unusable_hosts_are_refused_before_any_request(
    gh_client: TestClient, base_url: str
) -> None:
    pem, _ = _key()
    with respx.mock(assert_all_called=True):  # nothing may leave Hangar
        pre = gh_client.get(PREFLIGHT, params={"base_url": base_url})
        adopt = gh_client.post(
            EXISTING, json={"base_url": base_url, "app": "4471", "private_key": pem}
        )
        new = gh_client.get(NEW, params={"base_url": base_url}, follow_redirects=False)
    assert pre.status_code == 400 and adopt.status_code == 400
    assert new.status_code == 303
    assert new.headers["location"] == "/providers?connect_error=invalid_host"
    with pytest.raises(ValueError):
        validated_github_web_base(base_url)


def test_an_app_page_on_another_host_is_not_passed_on(gh_client: TestClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(url__regex=rf"{API}/apps/hangar-testserver-.+").mock(
            return_value=httpx.Response(200, json={"html_url": "javascript:alert(1)"})
        )
        router.get(f"{API}/apps/hangar-testserver").mock(
            return_value=httpx.Response(200, json={"html_url": "https://evil.example/apps/x"})
        )
        body = gh_client.get(PREFLIGHT).json()
    slug = body["name_check"]["slug"]
    assert body["name_check"]["app_url"] == f"https://github.com/apps/{slug}"
    assert body["legacy_name_check"]["app_url"] == "https://github.com/apps/hangar-testserver"
    assert same_github_host("https://github.com/apps/x", "https://GitHub.com/")
    assert not same_github_host("https://github.com.evil.example/apps/x", "https://github.com")


# ---------------------------------------------------------------- 8. odd GitHub replies


def test_a_non_json_200_on_the_name_probe_is_unchecked(gh_client: TestClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(url__regex=rf"{API}/apps/.+").mock(
            return_value=httpx.Response(200, text="<html>login</html>")
        )
        r = gh_client.get(PREFLIGHT)
    assert r.status_code == 200
    assert r.json()["name_check"]["status"] == "unchecked"
    assert r.json()["legacy_name_check"]["status"] == "unchecked"


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, json={}),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json=[1]),
    ],
)
def test_a_slug_lookup_without_an_id_is_a_clean_502(
    gh_client: TestClient, reply: httpx.Response
) -> None:
    pem, _ = _key()
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/apps/some-app").mock(return_value=reply)
        r = gh_client.post(EXISTING, json={"app": "some-app", "private_key": pem})
    assert r.status_code == 502, r.text
    assert _run(_registrations()) == []


def test_an_app_reply_that_is_not_an_object_is_a_clean_502(gh_client: TestClient) -> None:
    pem, _ = _key()
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(return_value=httpx.Response(200, json=["nope"]))
        r = gh_client.post(EXISTING, json={"app": "4471", "private_key": pem})
    assert r.status_code == 502, r.text


# ---------------------------------------------------------------- 9. identifier classification


def test_identifier_classification() -> None:
    classify = app_flow.classify_app_identifier
    assert classify("4471") == "app_id"
    assert classify("١٢٣") == "slug"  # Arabic-Indic digits are not an App ID
    assert classify("Iv1.0123456789abcdef") == "client_id"
    assert classify("Iv23liAbCdEfGhIjKlMn") == "client_id"
    assert classify("Ivy-app") == "slug"
    assert classify("Iv") == "slug"


def test_a_slug_that_starts_with_iv_is_resolved_as_a_slug(gh_client: TestClient) -> None:
    pem, pub = _key()
    with respx.mock(assert_all_called=False) as router:
        lookup = router.get(f"{API}/apps/ivy-app").mock(
            return_value=httpx.Response(200, json={"id": 4471, "slug": "ivy-app"})
        )
        router.get(f"{API}/app").mock(side_effect=_honours([pub], ex._app_body(slug="ivy-app")))
        r = gh_client.post(EXISTING, json={"app": "Ivy-app", "private_key": pem})
    assert r.status_code == 200, r.text
    assert lookup.called


def test_a_client_id_must_be_the_apps_own(gh_client: TestClient) -> None:
    pem, pub = _key()
    body = ex._app_body() | {"client_id": "Iv23liAbCdEfGhIjKlMn"}
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/app").mock(side_effect=_honours([pub], body))
        wrong = gh_client.post(EXISTING, json={"app": "Iv23liZZZZZZZZZZZZZZ", "private_key": pem})
        right = gh_client.post(EXISTING, json={"app": "Iv23liAbCdEfGhIjKlMn", "private_key": pem})
    assert wrong.status_code == 400 and "not the App you named" in wrong.json()["detail"]
    assert right.status_code == 200, right.text


# ---------------------------------------------------------------- 10. concurrent adoptions


def test_registration_writes_are_conditional(gh_client: TestClient) -> None:
    """Two adoptions that both saw "no App" (or the same App) cannot silently overwrite each
    other: the write names what it expects to replace and fails when that changed."""
    from hangar.persistence.repositories import write_app_registration_if

    async def go() -> tuple[bool, bool, bool, str]:
        async with get_sessionmaker()() as s:
            fields = {
                "base_url": "https://github.com",
                "slug": "a",
                "client_id": None,
                "private_key_ciphertext": encrypt("k"),
            }
            first = await write_app_registration_if(s, expected_app_id=None, app_id="1", **fields)
            await s.commit()
        async with get_sessionmaker()() as s:
            # A second "first adoption" that read the host empty before the first committed.
            second = await write_app_registration_if(s, expected_app_id=None, app_id="2", **fields)
            await s.rollback()
        async with get_sessionmaker()() as s:
            # A replacement that expected App 2 to be registered: App 1 is, so it is refused.
            stale = await write_app_registration_if(s, expected_app_id="2", app_id="3", **fields)
            await s.rollback()
        (reg,) = await _registrations()
        return first, second, stale, reg.app_id

    assert _run(go()) == (True, False, False, "1")
