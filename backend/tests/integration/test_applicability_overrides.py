"""Spec 018 US4 — operator applicability overrides (four endpoints, operator-only).

Seeded demo data: ``gh-main/hola`` and ``gh-main/hangar`` carry every repository fact, so every
check applies to them until an operator says otherwise.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from hangar.domain.models import ApplicabilityOverride, Repo
from hangar.persistence import repositories as repo_store
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import RepoRow
from hangar.services.sync import SyncService
from tests.applicability_helpers import all_facts_json
from tests.integration.agent_support import agent_app, bearer, issue

BASE = "/api/v1/applicability/overrides"
TWO = [
    {"connection_id": "gh-main", "repo_id": "hola"},
    {"connection_id": "gh-main", "repo_id": "hangar"},
]


def _run(coro):  # noqa: ANN001, ANN202
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _finding(client: TestClient, conn: str, repo: str, check_id: str) -> dict:
    detail = client.get(f"/api/v1/repos/{conn}/{repo}").json()
    return next(c for g in detail["check_groups"] for c in g["checks"] if c["id"] == check_id)


def _set(client: TestClient, check_id: str, decision: str, reason: str, repos: list[dict]):  # noqa: ANN202
    return client.post(
        BASE, json={"check_id": check_id, "decision": decision, "reason": reason, "repos": repos}
    )


def _history(client: TestClient) -> list[dict]:
    return client.get("/api/v1/policy/history").json()["events"]


def test_preview_equals_the_applied_result_and_each_repo_gets_one_history_entry(client) -> None:
    body = {
        "check_id": "pinned_deps",
        "decision": "not_applicable",
        "reason": "Dockerfile is a test fixture image",
        "repos": TWO,
    }
    before_scores = {
        r["repo_id"]: client.get(f"/api/v1/repos/gh-main/{r['repo_id']}").json()["score"]
        for r in TWO
    }
    preview = client.post(f"{BASE}/preview", json=body)
    assert preview.status_code == 200, preview.text
    assert _finding(client, "gh-main", "hola", "pinned_deps")["determination"] != (
        "not_applicable"
    )  # the preview changed nothing
    events_before = len(_history(client))

    applied = client.post(BASE, json=body)
    assert applied.status_code == 200, applied.text
    result = applied.json()
    assert result["impact"] == preview.json()
    impact = result["impact"]
    assert impact["check_id"] == "pinned_deps" and impact["decision"] == "not_applicable"
    assert impact["repo_count"] == 2 and impact["affected_count"] == 2
    assert {r["repo_id"] for r in impact["repos"]} == {"hola", "hangar"}
    assert all(r["removed"] == ["pinned_deps"] and r["added"] == [] for r in impact["repos"])
    for row in impact["repos"]:
        before = before_scores[row["repo_id"]]
        assert row["before"]["denominator"] == before["denominator"]
        assert row["after"]["denominator"] == before["denominator"] - 1

    events = result["events"]
    assert len(events) == 2 and len(_history(client)) == events_before + 2
    for e in events:
        assert e["scope"] == "repo" and e["actor"] == "local-operator"
        assert e["removed"] == ["pinned_deps"] and e["added"] == []
        assert e["annotation"] == (
            '-1 check (pinned_deps: not applicable, operator: "Dockerfile is a test fixture image")'
        )

    for r in TWO:
        f = _finding(client, "gh-main", r["repo_id"], "pinned_deps")
        assert (f["determination"], f["status"]) == ("not_applicable", "not_applicable")
        app = f["applicability"]
        assert app["source"] == "operator" and app["decision"] == "not_applicable"
        assert app["override"]["reason"] == "Dockerfile is a test fixture image"
        assert app["override"]["by"] == "local-operator"
        detail = client.get(f"/api/v1/repos/gh-main/{r['repo_id']}").json()
        assert "pinned_deps" in detail["score"]["applicability_overrides"]
        assert "pinned_deps" in detail["score"]["not_applicable_ids"]
        assert detail["score_history"][0]["annotation"].startswith("-1 check (pinned_deps")
    catalog = client.get("/api/v1/catalog").json()
    pinned = next(c for g in catalog["groups"] for c in g["checks"] if c["id"] == "pinned_deps")
    assert pinned["override_count"] == 2 and pinned["not_applicable_count"] >= 2


def test_setting_the_same_override_again_writes_nothing(client) -> None:
    assert _set(client, "pinned_deps", "not_applicable", "fixture", TWO[:1]).status_code == 200
    again = _set(client, "pinned_deps", "not_applicable", "fixture", TWO[:1]).json()
    assert again["events"] == []
    # A new reason is a change, recorded without moving the score.
    changed = _set(client, "pinned_deps", "not_applicable", "fixture image", TWO[:1]).json()
    (event,) = changed["events"]
    assert event["added"] == [] and event["removed"] == []
    assert event["annotation"].startswith("override set (pinned_deps: not applicable")


def test_validation_errors(client) -> None:
    for reason in ("   ", "\n\t"):
        r = _set(client, "pinned_deps", "not_applicable", reason, TWO)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "blank_reason", reason
    assert _set(client, "pinned_deps", "not_applicable", "", TWO).status_code == 422
    assert _set(client, "pinned_deps", "not_applicable", "x" * 501, TWO).status_code == 422
    many = [{"connection_id": "gh-main", "repo_id": f"r{i}"} for i in range(501)]
    assert _set(client, "pinned_deps", "not_applicable", "why", many).status_code == 422
    assert _set(client, "pinned_deps", "not_applicable", "why", []).status_code == 422
    r = _set(client, "no_such_check", "not_applicable", "why", TWO)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "unknown_check"
    r = _set(
        client,
        "pinned_deps",
        "not_applicable",
        "why",
        [{"connection_id": "gh-main", "repo_id": "nope"}],
    )
    assert r.status_code == 404 and r.json()["detail"]["code"] == "repo_not_found"
    # The same name on a connection that does not hold it is not found either.
    r = _set(
        client,
        "pinned_deps",
        "not_applicable",
        "why",
        [{"connection_id": "gitea", "repo_id": "hola"}],
    )
    assert r.status_code == 404 and r.json()["detail"]["code"] == "repo_not_found"
    r = _set(client, "license", "applies", "why", TWO)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "no_rule"
    # The previews validate exactly like the writes.
    r = client.post(
        f"{BASE}/preview",
        json={"check_id": "license", "decision": "applies", "reason": "why", "repos": TWO},
    )
    assert r.status_code == 422 and r.json()["detail"]["code"] == "no_rule"
    r = client.post(f"{BASE}/clear/preview", json={"check_id": "nope", "repos": TWO})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "unknown_check"
    # Nothing was written by any refused request.
    assert all(e["actor"] != "local-operator" for e in _history(client))


def test_not_applicable_on_a_check_without_a_rule_is_allowed(client) -> None:
    r = _set(client, "license", "not_applicable", "Vendored mirror, upstream licence", TWO[:1])
    assert r.status_code == 200
    f = _finding(client, "gh-main", "hola", "license")
    assert f["determination"] == "not_applicable" and f["applicability"]["rule"] is None


def test_applies_where_the_fact_is_no_brings_the_check_back(client) -> None:
    lan = {"connection_id": "gitea", "repo_id": "lan-dns"}
    assert _finding(client, "gitea", "lan-dns", "pinned_deps")["determination"] == (
        "not_applicable"
    )
    r = _set(client, "pinned_deps", "applies", "Dockerfile lives in docker/", [lan])
    assert r.status_code == 200
    (event,) = r.json()["events"]
    assert event["added"] == ["pinned_deps"]
    assert event["annotation"] == (
        '+1 check (pinned_deps: applies, operator: "Dockerfile lives in docker/")'
    )
    f = _finding(client, "gitea", "lan-dns", "pinned_deps")
    assert f["determination"] != "not_applicable"
    assert "operator override" in f["evidence"]


def test_clear_restores_the_derived_decision_without_a_sync(client) -> None:
    hola = TWO[:1]
    _set(client, "pinned_deps", "not_applicable", "fixture", hola)
    preview = client.post(f"{BASE}/clear/preview", json={"check_id": "pinned_deps", "repos": hola})
    assert preview.status_code == 200 and preview.json()["decision"] == "cleared"
    cleared = client.post(f"{BASE}/clear", json={"check_id": "pinned_deps", "repos": hola})
    assert cleared.status_code == 200
    assert cleared.json()["impact"] == preview.json()
    (event,) = cleared.json()["events"]
    assert event["added"] == ["pinned_deps"]
    assert event["annotation"] == "+1 check; override cleared (pinned_deps)"
    f = _finding(client, "gh-main", "hola", "pinned_deps")
    assert f["applicability"]["source"] == "derived" and f["applicability"]["override"] is None
    # Clearing a repo with no override is a no-op: no history entry.
    again = client.post(f"{BASE}/clear", json={"check_id": "pinned_deps", "repos": hola})
    assert again.status_code == 200 and again.json()["events"] == []


def test_overrides_are_per_connection_and_follow_renames_and_deletions(client) -> None:
    async def setup() -> None:
        async with get_sessionmaker()() as s:
            s.add(
                RepoRow(
                    id="hola",
                    connection_id="gh-labs",
                    description="",
                    default_branch="main",
                    fails=[],
                    unknowns=[],
                    alerts={},
                    traits=all_facts_json(),
                )
            )
            await s.commit()

    _run(setup())
    _set(client, "pinned_deps", "not_applicable", "fixture", TWO[:1])
    twin = _finding(client, "gh-labs", "hola", "pinned_deps")
    assert twin["determination"] != "not_applicable" and twin["applicability"]["override"] is None

    async def rename_then_delete() -> tuple[Repo | None, Repo | None]:
        async with get_sessionmaker()() as s:
            await repo_store.rename_repos(s, "gh-main", {"hola": "hola-renamed"})
            renamed = await repo_store.get_repo(s, "hola-renamed", "gh-main")
            listed = {r.id for r in await repo_store.list_repos(s, "gh-main")} - {"hola-renamed"}
            await repo_store.prune_repos_not_listed(s, "gh-main", listed)
            s.add(
                RepoRow(
                    id="hola-renamed",
                    connection_id="gh-main",
                    description="",
                    default_branch="main",
                    fails=[],
                    unknowns=[],
                    alerts={},
                    traits=all_facts_json(),
                )
            )
            await s.commit()
            return renamed, await repo_store.get_repo(s, "hola-renamed", "gh-main")

    renamed, recreated = _run(rename_then_delete())
    assert renamed is not None and "pinned_deps" in renamed.applicability_overrides
    # A repository that is deleted takes its override with it; the name reused starts clean.
    assert recreated is not None and recreated.applicability_overrides == {}


def test_a_sync_never_writes_or_drops_an_override(client) -> None:
    _set(client, "pinned_deps", "not_applicable", "fixture", TWO[:1])

    async def sync_twice() -> Repo | None:
        sm = get_sessionmaker()
        async with sm() as s:
            stored = await repo_store.get_repo(s, "hola", "gh-main")
            assert stored is not None
            svc = SyncService(sm)
            # A snapshot as an adapter returns it (no overrides) …
            await svc._upsert_repo(s, stored.model_copy(update={"applicability_overrides": {}}))
            # … or one that somehow carries others: neither reaches the stored overrides.
            other = stored.model_copy(
                update={
                    "applicability_overrides": {
                        "lockfile": stored.applicability_overrides["pinned_deps"]
                    }
                }
            )
            await svc._upsert_repo(s, other)
            await s.commit()
            return await repo_store.get_repo(s, "hola", "gh-main")

    after = _run(sync_twice())
    assert after is not None and set(after.applicability_overrides) == {"pinned_deps"}


_FA = {
    "HANGAR_ACCESS_MODE": "forward-auth",
    "HANGAR_FORWARD_AUTH_ALLOWED_USER": "paul",
    "HANGAR_TRUSTED_PROXY_SECRET": "p" * 40,
}
_PROXY = {"X-Hangar-Proxy-Secret": "p" * 40}


def test_the_override_endpoints_refuse_an_agent_token(monkeypatch) -> None:
    with agent_app(monkeypatch, HANGAR_AGENT_FIX_PR="true", **_FA) as c:
        token, _ = issue(
            c,
            ["gh-main"],
            scopes=["findings:read", "verify", "fix:pr"],
            repos=TWO,
            headers={**_PROXY, "Remote-User": "paul"},
        )
        override = {
            "check_id": "pinned_deps",
            "decision": "not_applicable",
            "reason": "agent says so",
            "repos": TWO,
        }
        clear = {"check_id": "pinned_deps", "repos": TWO}
        for path, body in (
            (f"{BASE}/preview", override),
            (BASE, override),
            (f"{BASE}/clear/preview", clear),
            (f"{BASE}/clear", clear),
        ):
            r = c.post(path, json=body, headers={**bearer(token), **_PROXY})
            assert r.status_code == 401, path
        # Nothing was written.
        hola = c.get("/api/v1/repos/gh-main/hola", headers={**_PROXY, "Remote-User": "paul"}).json()
        assert hola["score"]["applicability_overrides"] == []
    # And the agent surface has no route for them at all.
    from hangar.api import agent

    assert not [r for r in agent.router.routes if "applicability" in getattr(r, "path", "")]


# ------------------------------------------ review finding 2: concurrent overrides on one repo
def _ov(reason: str) -> ApplicabilityOverride:
    return ApplicabilityOverride(
        decision="not_applicable", reason=reason, by="ops", at=datetime(2026, 12, 1, tzinfo=UTC)
    )


async def _stored_overrides(conn: str, repo: str) -> set[str]:
    async with get_sessionmaker()() as s:
        row = await s.get(RepoRow, (repo, conn))
        assert row is not None
        return set((row.applicability_overrides or {}).keys())


def test_a_session_holding_a_stale_copy_of_the_repo_keeps_anothers_override(client) -> None:
    """Session A loaded the repo before session B set an override on another check; A's write
    must start from the stored row, not its identity-map copy, or B's override is lost."""

    async def go() -> set[str]:
        sm = get_sessionmaker()
        async with sm() as a, sm() as b:
            # A's copy, pre-B — held, so the (weak-referencing) identity map keeps it.
            held = await a.get(RepoRow, ("hola", "gh-main"))
            assert held is not None and held.applicability_overrides is None
            assert await repo_store.set_applicability_override(
                b, "gh-main", "hola", "pinned_deps", _ov("B")
            )
            await b.commit()
            assert await repo_store.set_applicability_override(
                a, "gh-main", "hola", "lockfile", _ov("A")
            )
            await a.commit()
            assert set(held.applicability_overrides or {}) == {"pinned_deps", "lockfile"}
        return await _stored_overrides("gh-main", "hola")

    assert {"pinned_deps", "lockfile"} <= _run(go())


def test_interleaved_overrides_on_one_repo_both_survive(client) -> None:
    """A sets its override (uncommitted); B's override on another check waits for A's commit
    and then writes on top of it — never over it."""

    async def go() -> set[str]:
        sm = get_sessionmaker()
        async with sm() as a, sm() as b:
            assert await repo_store.set_applicability_override(
                a, "gh-main", "hola", "pinned_deps", _ov("A")
            )

            async def b_writes() -> None:
                assert await repo_store.set_applicability_override(
                    b, "gh-main", "hola", "lockfile", _ov("B")
                )
                await b.commit()

            task = asyncio.create_task(b_writes())
            await asyncio.sleep(0.3)  # B has read (or is waiting to); A commits after it
            await a.commit()
            await task
        return await _stored_overrides("gh-main", "hola")

    assert {"pinned_deps", "lockfile"} <= _run(go())


def test_interleaved_acceptances_on_one_repo_both_survive(client) -> None:
    async def go() -> set[str]:
        sm = get_sessionmaker()
        now = datetime(2026, 12, 1, tzinfo=UTC)
        async with sm() as a, sm() as b:
            await repo_store.set_repo_acceptance(
                a, "gh-main", "hola", accept=["check_a"], withdraw=[], actor="A", at=now
            )

            async def b_writes() -> None:
                await repo_store.set_repo_acceptance(
                    b, "gh-main", "hola", accept=["check_b"], withdraw=[], actor="B", at=now
                )
                await b.commit()

            task = asyncio.create_task(b_writes())
            await asyncio.sleep(0.3)
            await a.commit()
            await task
        async with sm() as s:
            row = await s.get(RepoRow, ("hola", "gh-main"))
            assert row is not None
            return set((row.accepted_checks or {}).keys())

    assert {"check_a", "check_b"} <= _run(go())


def test_a_repo_removed_mid_apply_fails_the_request_and_writes_nothing(client, monkeypatch) -> None:
    """The impact listed both repos; if one is gone when its write comes, the request must not
    report the impact as applied while skipping it — nothing is written (all or nothing)."""
    real = repo_store.set_applicability_override

    async def vanishing(session, connection_id, repo_id, check_id, override):  # noqa: ANN001, ANN202
        if repo_id == "hangar":
            return None  # as if a sync removed the repo after the plan was made
        return await real(session, connection_id, repo_id, check_id, override)

    monkeypatch.setattr(repo_store, "set_applicability_override", vanishing)
    events_before = len(_history(client))

    resp = _set(client, "pinned_deps", "not_applicable", "Fixture image", TWO)

    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"]["code"] == "repo_not_found"
    assert "hangar" in resp.json()["detail"]["message"]
    assert len(_history(client)) == events_before
    assert _finding(client, "gh-main", "hola", "pinned_deps")["determination"] != "not_applicable"


# ------------------------------------ review finding 4: demo installs upgraded past spec 018
def test_an_upgraded_demo_repo_gets_its_fixture_facts_and_a_figure(client) -> None:
    """A demo connection is never synced; a demo repo stored before facts existed (NULL traits)
    must not read *awaiting evaluation* forever — startup records the fixture's own facts."""

    async def null_traits() -> None:
        async with get_sessionmaker()() as s:
            row = await s.get(RepoRow, ("hola", "gh-main"))
            assert row is not None and row.traits is not None
            row.traits = None
            await s.commit()

    _run(null_traits())
    stuck = client.get("/api/v1/repos/gh-main/hola").json()["score"]
    assert stuck["unmeasured_reason"] == "awaiting_evaluation"
    # A sync does not help: demo connections are skipped.
    _run(SyncService(get_sessionmaker()).sync_connection("gh-main"))
    assert client.get("/api/v1/repos/gh-main/hola").json()["score"]["unmeasured_reason"] == (
        "awaiting_evaluation"
    )

    _run(SyncService(get_sessionmaker()).ensure_seed())  # what startup runs

    score = client.get("/api/v1/repos/gh-main/hola").json()["score"]
    assert score["measured"] and score["unmeasured_reason"] is None
    detail = client.get("/api/v1/repos/gh-main/hola").json()
    assert all(f["evidence"] != "Awaiting re-evaluation on the next sync" for f in detail["traits"])
    # Idempotent: a second start changes nothing.
    from hangar.persistence.seed import backfill_demo_facts

    async def again() -> int:
        async with get_sessionmaker()() as s:
            return await backfill_demo_facts(s)

    assert _run(again()) == 0


# ----------------------- review of #296: demo installs upgraded past catalog v3 (``public``)
def test_a_v0_5_0_demo_repo_gets_the_missing_fact_and_the_new_check(client) -> None:
    """A v0.5.0 demo repo has facts, but not ``public``, and its stored determinations predate
    ``private_vulnerability_reporting``. Demo connections never sync, so startup merges the
    fixture's missing fact and the new check's simulated determination in — recorded facts
    untouched — and the figure is the fresh-seed one, not stuck awaiting or undetermined."""
    targets = [("hola", "gh-main"), ("lan-dns", "gitea")]
    fresh = {
        (r, c): client.get(f"/api/v1/repos/{c}/{r}").json()["score"]["score_pct"]
        for r, c in targets
    }

    async def as_v0_5_0() -> None:
        async with get_sessionmaker()() as s:
            for key in targets:
                row = await s.get(RepoRow, key)
                assert row is not None and row.traits is not None and "public" in row.traits
                pvr = "private_vulnerability_reporting"
                row.traits = {
                    **{k: v for k, v in row.traits.items() if k != "public"},
                    # Same value, own evidence: proves a recorded fact is left alone.
                    "has_workflows": {
                        **row.traits["has_workflows"],
                        "evidence": "recorded before the upgrade",
                    },
                }
                row.evaluated = [c for c in row.evaluated if c != pvr]
                row.unknowns = [c for c in row.unknowns if c != pvr]
                row.unknown_reasons = {k: v for k, v in row.unknown_reasons.items() if k != pvr}
            await s.commit()

    _run(as_v0_5_0())
    for r, c in targets:
        stuck = client.get(f"/api/v1/repos/{c}/{r}").json()
        # A fact the snapshot never recorded: the figure waits, it is not lowered (finding 3).
        assert stuck["score"]["unmeasured_reason"] == "awaiting_evaluation", r
        assert _finding(client, c, r, "secret_scanning")["determination"] == "unknown"

    _run(SyncService(get_sessionmaker()).ensure_seed())  # what startup runs

    for r, c in targets:
        detail = client.get(f"/api/v1/repos/{c}/{r}").json()
        assert detail["score"]["measured"], r
        assert detail["score"]["score_pct"] == fresh[(r, c)], r
        traits = {t["id"]: t for t in detail["traits"]}
        assert traits["public"]["value"] is True
        assert traits["has_workflows"]["evidence"] == "recorded before the upgrade"  # untouched
        pvr = _finding(client, c, r, "private_vulnerability_reporting")
        assert pvr["determination"] != "unknown" or pvr["unknown_reason"] == "unavailable", r
    assert (
        _finding(client, "gh-main", "hola", "private_vulnerability_reporting")["determination"]
        == "verified_pass"
    )
    gitea_pvr = _finding(client, "gitea", "lan-dns", "private_vulnerability_reporting")
    assert (gitea_pvr["determination"], gitea_pvr["unknown_reason"]) == ("unknown", "unavailable")

    from hangar.persistence.seed import backfill_demo_facts

    async def again() -> int:
        async with get_sessionmaker()() as s:
            return await backfill_demo_facts(s)

    assert _run(again()) == 0  # idempotent
