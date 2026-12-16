"""Restore-drill isolation: ``HANGAR_ISOLATE_PROVIDERS`` (spec 007 US5).

A drill instance restored from production may hold real credentials and the real key. With
isolation on, no path may reach a provider adapter for a live connection; demo connections
keep working; the switch is visible; and it never relaxes a security gate.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from structlog.testing import capture_logs

from hangar.config import Settings, set_settings
from hangar.isolation import ProviderIsolatedError, refuses
from tests.recovery_helpers import LIVE_ID, load_fixture, use_database


class _AdapterReached(AssertionError):
    pass


@pytest.fixture
def no_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any lookup of a concrete (live) adapter fails the test."""
    from hangar.providers import registry

    def _forbidden(provider_type: str) -> object:
        raise _AdapterReached(f"a live adapter was reached ({provider_type})")

    monkeypatch.setattr(registry, "get_provider", _forbidden)


@pytest.fixture
def drill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """A restored instance (the v0.3.11 fixture, upgraded) running with isolation on."""
    from hangar.main import create_app

    db = load_fixture(tmp_path / "hangar.db")
    use_database(monkeypatch, db, HANGAR_ISOLATE_PROVIDERS="true")
    with TestClient(create_app()) as client:
        yield client


@pytest.mark.parametrize("value", ["true", "TRUE", "1", "yes", "on", " true "])
def test_truthy_values_enable_isolation(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("HANGAR_ISOLATE_PROVIDERS", value)
    assert Settings().isolate_providers is True


@pytest.mark.parametrize("value", ["", "false", "0", "no", "off", "False"])
def test_falsy_and_empty_values_leave_it_off(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("HANGAR_ISOLATE_PROVIDERS", value)
    assert Settings().isolate_providers is False


@pytest.mark.parametrize("value", ["maybe", "enabled", "ture", "2"])
def test_an_unreadable_value_refuses_to_start(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("HANGAR_ISOLATE_PROVIDERS", value)
    with pytest.raises(ValidationError, match="HANGAR_ISOLATE_PROVIDERS"):
        Settings()


def test_isolation_is_announced_and_the_poller_does_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hangar import main
    from hangar.services.sync import SyncService

    started: list[bool] = []
    monkeypatch.setattr(main, "_is_testing", lambda: False)
    monkeypatch.setattr(SyncService, "start", lambda self: started.append(True))
    use_database(monkeypatch, load_fixture(tmp_path / "hangar.db"), HANGAR_ISOLATE_PROVIDERS="1")
    app = main.create_app()
    with capture_logs() as logs, TestClient(app) as client:
        warnings = {w["code"] for w in client.get("/api/v1/access").json()["warnings"]}
    assert started == []
    assert "provider-isolation" in warnings
    assert any(e["event"] == "startup.provider_isolation" for e in logs)


def test_without_isolation_the_poller_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hangar import main
    from hangar.services.sync import SyncService

    started: list[bool] = []
    monkeypatch.setattr(main, "_is_testing", lambda: False)
    monkeypatch.setattr(SyncService, "start", lambda self: started.append(True))
    monkeypatch.setattr(SyncService, "shutdown", lambda self: None)
    use_database(monkeypatch, load_fixture(tmp_path / "hangar.db"))
    with TestClient(main.create_app()) as client:
        warnings = {w["code"] for w in client.get("/api/v1/access").json()["warnings"]}
    assert started == [True]
    assert "provider-isolation" not in warnings


@pytest.mark.usefixtures("no_adapter")
def test_remediation_on_a_live_connection_is_refused(drill: TestClient) -> None:
    r = drill.post(
        f"/api/v1/repos/{LIVE_ID}/hangar/checks/security_md/remediate", json={"kind": "config_pr"}
    )
    assert r.status_code == 409
    assert "HANGAR_ISOLATE_PROVIDERS" in r.json()["detail"]


@pytest.mark.usefixtures("no_adapter")
def test_merge_confirmation_on_a_live_connection_is_refused(drill: TestClient) -> None:
    r = drill.post(f"/api/v1/repos/{LIVE_ID}/hangar/checks/security_md/merge")
    assert r.status_code == 409


@pytest.mark.usefixtures("no_adapter")
@pytest.mark.parametrize(
    ("method", "action"), [("get", "remediation-preview"), ("post", "reconcile")]
)
def test_spec_009_preview_and_reconcile_on_a_live_connection_are_refused(
    drill: TestClient, method: str, action: str
) -> None:
    """The preview and "Check with provider" read the provider, so isolation refuses them."""
    r = getattr(drill, method)(f"/api/v1/repos/{LIVE_ID}/hangar/checks/security_md/{action}")
    assert r.status_code == 409
    assert "HANGAR_ISOLATE_PROVIDERS" in r.json()["detail"]


@pytest.mark.usefixtures("no_adapter")
def test_listing_a_live_connections_repos_is_refused(drill: TestClient) -> None:
    r = drill.get(f"/api/v1/providers/{LIVE_ID}/repos")
    assert r.status_code == 409


@pytest.mark.usefixtures("no_adapter")
def test_bulk_remediation_refuses_live_targets_and_serves_demo_ones(drill: TestClient) -> None:
    r = drill.post(
        "/api/v1/checks/security_md/bulk-plans",
        json={
            "targets": [
                {"connection_id": LIVE_ID, "repo_id": "hangar"},
                {"connection_id": "gh-main", "repo_id": "get2know-web"},
            ]
        },
    )
    assert r.status_code == 200, r.text
    results = {x["connection_id"]: x for x in r.json()["targets"]}
    # Spec 011: a live target under isolation is excluded with the refusal, never previewed.
    assert results[LIVE_ID]["exclusion_reason"] == "credential_unavailable"
    assert "HANGAR_ISOLATE_PROVIDERS" in (results[LIVE_ID]["detail"] or "")
    assert results["gh-main"]["disposition"] == "included"


@pytest.mark.usefixtures("no_adapter")
async def test_sync_of_a_live_connection_never_reaches_the_adapter(drill: TestClient) -> None:
    sync = drill.app.state.sync  # type: ignore[attr-defined]
    with capture_logs() as logs:
        assert await sync.sync_connection(LIVE_ID) == 0
    events = [e for e in logs if e["event"] == "sync.credential_unavailable"]
    assert events and events[0]["reason"] == "ProviderIsolatedError"


@pytest.mark.usefixtures("no_adapter")
def test_demo_connections_keep_working(drill: TestClient) -> None:
    r = drill.post(
        "/api/v1/repos/gh-main/dotfiles/checks/license/remediate", json={"kind": "config_pr"}
    )
    assert r.status_code == 200, r.text


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/v1/providers/github/app/new"),
        ("GET", "/api/v1/providers/github/app/created?code=x&state=y"),
        ("GET", "/api/v1/providers/github/app/installed?installation_id=1&state=y"),
        ("DELETE", f"/api/v1/providers/{LIVE_ID}"),
        ("DELETE", "/api/v1/providers/gh-main"),
    ],
)
def test_provider_routes_outside_the_seam_are_refused(
    drill: TestClient, method: str, path: str
) -> None:
    r = drill.request(method, path, follow_redirects=False)
    assert r.status_code == 409
    ids = {c["id"] for c in drill.get("/api/v1/providers").json()["connections"]}
    assert LIVE_ID in ids and "gh-main" in ids


def test_refused_route_predicate_is_narrow() -> None:
    assert refuses("GET", "/api/v1/providers/github/app/new")
    assert refuses("DELETE", "/api/v1/providers/x")
    assert not refuses("GET", "/api/v1/providers")
    assert not refuses("PUT", "/api/v1/providers/x/repos")
    assert not refuses("GET", "/api/v1/providers/github/apps")  # a sibling, not the flow


def test_isolation_error_is_a_fail_closed_credential_error() -> None:
    from hangar.persistence.crypto import CredentialMissingError

    assert issubclass(ProviderIsolatedError, CredentialMissingError)


def test_isolation_does_not_relax_the_access_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hangar.main import create_app

    use_database(
        monkeypatch,
        load_fixture(tmp_path / "hangar.db"),
        HANGAR_ISOLATE_PROVIDERS="true",
        HANGAR_ACCESS_MODE="forward-auth",
        HANGAR_TRUSTED_PROXY_SECRET="proxy-secret-for-the-isolation-tests-0001",
        HANGAR_FORWARD_AUTH_ALLOWED_USER="paul",
    )
    with TestClient(create_app()) as client:
        anonymous = client.get("/api/v1/providers")
        refused_route = client.delete("/api/v1/providers/gh-main")
        admitted = client.get(
            "/api/v1/providers",
            headers={
                "Remote-User": "paul",
                "X-Hangar-Proxy-Secret": "proxy-secret-for-the-isolation-tests-0001",
            },
        )
    assert anonymous.status_code in (401, 403)
    # The access boundary answers first: an anonymous caller never learns about isolation.
    assert refused_route.status_code == anonymous.status_code
    assert admitted.status_code == 200


def test_isolation_does_not_relax_the_key_requirement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hangar.main import create_app

    use_database(
        monkeypatch, load_fixture(tmp_path / "hangar.db"), key=None, HANGAR_ISOLATE_PROVIDERS="1"
    )
    with TestClient(create_app()) as client:
        codes = {w["code"] for w in client.get("/api/v1/access").json()["warnings"]}
        r = client.post(
            "/api/v1/providers",
            json={"provider_type": "github", "label": "gh:x", "scope": "s", "credential": "t" * 40},
        )
    assert {"provider-isolation", "no-encryption-key"} <= codes
    assert r.status_code == 409
    set_settings(Settings())
