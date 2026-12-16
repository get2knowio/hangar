"""Spec 006 FR-026 / SC-008 — ordinary dashboard reads make no provider calls.

Live GitHub and Gitea connections with cached repos; every outbound HTTP request is caught
by respx. Rendering the overview, scorecard, repo detail, catalog, policy, providers,
health and audit must serve the cache only. (The repo picker,
``GET /providers/{id}/repos``, is an explicit live listing an operator opens on purpose and
is excluded by the spec.)
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import respx

from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import RepoRow


async def _cache(connection_id: str, names: list[str]) -> None:
    async with get_sessionmaker()() as s:
        for name in names:
            s.add(
                RepoRow(
                    id=name,
                    connection_id=connection_id,
                    description=f"cached {name}",
                    fails=["license"],
                    unknowns=[],
                    alerts={},
                    evaluated=["license"],
                    last_evaluated_at=datetime.now(UTC),
                    last_attempt_at=datetime.now(UTC),
                )
            )
        await s.commit()


def _add(client, payload: dict) -> str:
    r = client.post("/api/v1/providers", json=payload)
    assert r.status_code in (200, 201), r.text
    return next(
        c["id"]
        for c in client.get("/api/v1/providers").json()["connections"]
        if c["label"] == payload["label"]
    )


def test_dashboard_reads_make_no_provider_requests(client) -> None:
    with respx.mock(assert_all_called=False) as router:
        outbound = router.route().mock(return_value=httpx.Response(599))
        gh = _add(
            client,
            {"provider_type": "github", "label": "gh:live", "scope": "org", "credential": "ghp_x"},
        )
        gt = _add(
            client,
            {
                "provider_type": "gitea",
                "label": "gitea:live",
                "scope": "org",
                "credential": "tok",
                "base_url": "https://gitea.example.com",
            },
        )
        client.portal.call(_cache, gh, ["api", "web"])
        client.portal.call(_cache, gt, ["infra"])
        # Adding a connection may kick off its first background sync; only reads count here.
        outbound.calls.reset()
        before = len(router.calls)

        paths = [
            "/api/v1/fleet/overview",
            "/api/v1/fleet/scorecard",
            "/api/v1/catalog",
            "/api/v1/policy",
            "/api/v1/providers",
            "/api/v1/providers/audit",
            "/api/v1/health",
            f"/api/v1/repos/{gh}/api",
            f"/api/v1/repos/{gt}/infra",
        ]
        for _ in range(3):
            for path in paths:
                r = client.get(path)
                assert r.status_code == 200, (path, r.text)

        made = [str(c.request.url) for c in list(router.calls)[before:]]
        assert made == [], f"dashboard reads called the provider: {made}"

    overview = client.get("/api/v1/fleet/overview").json()
    names = {(r["connection_id"], r["id"]) for r in overview["repos"]}
    assert {(gh, "api"), (gh, "web"), (gt, "infra")} <= names
