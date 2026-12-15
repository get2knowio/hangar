"""Spec 004 US5 / README-HANGAR-JSON — `.hangar.json` applies and lifts through the poller.

Driven through ``SyncService.sync_connection`` (the scheduled poll path) with the real Gitea
adapter against a mocked Gitea API, and read back through the repo-detail endpoint: the
suppression applies on the sync after the file is committed and is lifted — the check is
scored again — on the sync after it is removed.
"""

from __future__ import annotations

import httpx
import respx

from hangar.persistence.db import get_sessionmaker
from hangar.services import connections as conn_service
from hangar.services.sync import SyncService
from tests.integration import test_gitea_interrogate as gt


def _checks(client, connection_id: str) -> tuple[dict[str, dict], dict]:
    body = client.get(f"/api/v1/repos/{connection_id}/hangar").json()
    return {c["id"]: c for g in body["check_groups"] for c in g["checks"]}, body


async def _add_connection() -> str:
    sm = get_sessionmaker()
    async with sm() as session:
        conn = await conn_service.add_connection(
            session,
            provider_type="gitea",
            label="gitea:acme",
            scope="org",
            credential="pat-secret",
            owner="acme",
            base_url=gt.WEB,
        )
        await session.commit()
        return conn.id


def _register(mock: respx.MockRouter, hangar_json: httpx.Response | None) -> None:
    mock.get(f"{gt.API}/orgs/acme/repos").mock(
        return_value=httpx.Response(200, json=[{"name": "hangar", "private": False}])
    )
    if hangar_json is not None:
        mock.get(f"{gt.API}/repos/acme/hangar/contents/.hangar.json").mock(return_value=hangar_json)
    gt._routes(mock, protection=httpx.Response(200, json={"branch_name": "main"}))


@respx.mock(base_url=gt.API, assert_all_called=False)
async def test_suppression_applies_then_lifts_on_the_next_sync(client, respx_mock) -> None:
    connection_id = await _add_connection()
    sync = SyncService(get_sessionmaker())

    # Sync 1: the file suppresses a failing check (security_md) with a reason, plus a bare id.
    _register(
        respx_mock,
        gt._contents_b64(
            '{"version": 1, "ignore": [{"check": "security_md", "reason": "Docs-only repo"},'
            ' "changelog", "no_such_check", 42]}'
        ),
    )
    assert await sync.sync_connection(connection_id) == 1
    checks, body = _checks(client, connection_id)
    assert checks["security_md"]["status"] == "suppressed"
    assert checks["security_md"]["evidence"] == "Docs-only repo"
    assert checks["changelog"]["evidence"] == "Suppressed by .hangar.json"  # empty reason
    assert body["score"]["suppressed"] == 2
    suppressed_denominator = body["score"]["denominator"]

    # Sync 2: the file is gone (404) → the next snapshot carries no suppressions and the
    # previously suppressed failing check is scored again.
    respx_mock.routes.clear()
    _register(respx_mock, None)
    assert await sync.sync_connection(connection_id) == 1
    checks, body = _checks(client, connection_id)
    assert checks["security_md"]["status"] == "fail"
    assert checks["security_md"]["determination"] == "fail"
    assert body["score"]["suppressed"] == 0
    assert body["score"]["denominator"] == suppressed_denominator + 2


@respx.mock(base_url=gt.API, assert_all_called=False)
async def test_malformed_hangar_json_through_the_poller_suppresses_nothing(
    client, respx_mock
) -> None:
    connection_id = await _add_connection()
    _register(respx_mock, gt._contents_b64("{ not json"))
    assert await SyncService(get_sessionmaker()).sync_connection(connection_id) == 1
    checks, body = _checks(client, connection_id)
    assert body["score"]["suppressed"] == 0
    assert checks["security_md"]["status"] == "fail"  # the rest of the snapshot is intact
