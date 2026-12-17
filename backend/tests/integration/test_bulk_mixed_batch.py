"""Spec 011 SC-001: the prompt's mixed batch, end to end through the HTTP API.

Live GitHub connections served by the REAL GitHub adapter and its real HTTP client, against
the stateful respx fakes spec 009 uses (``remediation_fakes.FakeGitHub``). The batch holds:

- the same repo name, ``api``, under three connections (``acme``, ``beta``, ``gamma``);
- a repo whose ``.hangar.json`` suppresses the check (``acme/docs``);
- a read-only connection (``ro/api``);
- an existing Hangar PR the provider reports but Hangar never recorded (``beta/web``);
- a provider timeout AFTER the provider accepted the PR (``acme/svc``);
- a grant revoked between planning and execution (``gamma/api``);
- a repo that starts failing only after the plan was frozen (``acme/late``).

It asserts zero out-of-scope writes, at most one PR per target across a retry, an
attributable and redacted result for every target, and that the counts a client sees equal
the durable per-target history after a restart and after a connection is removed.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from hangar.config import get_settings
from hangar.domain.checks import all_checks
from hangar.persistence import repositories as repo_store
from hangar.persistence.crypto import encrypt
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AuditRow, BulkTargetRow, ConnectionRow, RepoRow
from tests.integration.remediation_fakes import GITHUB_API, FakeGitHub


@pytest.fixture(autouse=True)
def _bulk_writes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bulk writes are off by default for the beta; these tests exercise them, so opt in."""
    monkeypatch.setattr(get_settings(), "bulk_writes", True)


CHECK = "security_md"
WRITE_CAPS = ["read_files", "read_settings", "write_settings", "open_pull_request", "deep_link"]
READ_CAPS = ["read_files", "read_settings", "deep_link"]
TOKENS = {c: f"ghp_bulk_{c}_SECRET_0123456789abcdef" for c in ("acme", "beta", "gamma", "ro")}
EVALUATED = [c.id for c in all_checks()]


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _seed() -> None:
    async with get_sessionmaker()() as s:
        for conn, caps in (
            ("acme", WRITE_CAPS),
            ("beta", WRITE_CAPS),
            ("gamma", WRITE_CAPS),
            ("ro", READ_CAPS),
        ):
            s.add(
                ConnectionRow(
                    id=conn, label=f"gh:{conn}", provider_type="github", scope="org",
                    auth_mode="pat", owner=conn, base_url="https://github.com", is_demo=False,
                    granted_capabilities=caps, credential_ciphertext=encrypt(TOKENS[conn]),
                    created_at=datetime.now(UTC),
                )
            )  # fmt: skip
        await s.flush()
        repos = [
            ("acme", "api", [CHECK], None),
            ("acme", "docs", [CHECK], {CHECK: "documentation-only repository"}),
            ("acme", "svc", [CHECK], None),
            ("acme", "late", [], None),
            ("beta", "api", [CHECK], None),
            ("beta", "web", [CHECK], None),
            ("gamma", "api", [CHECK], None),
            ("ro", "api", [CHECK], None),
        ]
        for conn, name, fails, suppressions in repos:
            s.add(
                RepoRow(
                    id=name, connection_id=conn, description="", default_branch="main",
                    fails=fails, unknowns=[], evaluated=EVALUATED, suppressions=suppressions,
                    last_evaluated_at=datetime.now(UTC), alerts={}, pull_requests=[],
                )
            )  # fmt: skip
        await s.commit()


@pytest.fixture
def world() -> Iterator[dict[tuple[str, str], FakeGitHub]]:
    fakes = {
        (owner, name): FakeGitHub(owner=owner, name=name)
        for owner, name in [
            ("acme", "api"), ("acme", "docs"), ("acme", "svc"), ("acme", "late"),
            ("beta", "api"), ("beta", "web"), ("gamma", "api"), ("ro", "api"),
        ]
    }  # fmt: skip
    # An open Hangar PR Hangar never recorded locally (opened before a restore, say).
    fakes[("beta", "web")].branch_from_base(f"hangar/{CHECK}", edits={"SECURITY.md": "# x\n"})
    fakes[("beta", "web")].open_pr(f"hangar/{CHECK}", 12)
    with respx.mock(base_url=GITHUB_API, assert_all_called=False) as mock:
        for fake in fakes.values():
            fake.install(mock)
        yield fakes


def _client() -> TestClient:
    from hangar.main import create_app

    return TestClient(create_app())


def _wait(client: TestClient, run_id: str) -> dict:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        run = client.get(f"/api/v1/bulk-runs/{run_id}").json()
        if run["status"] not in ("running", "cancelling"):
            return run
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not finish: {run}")


def _by(run: dict) -> dict[tuple[str, str], dict]:
    return {(t["connection_id"], t["repo_id"]): t for t in run["targets"]}


async def _target_rows(run_id: str) -> list[BulkTargetRow]:
    async with get_sessionmaker()() as s:
        rows = await s.execute(select(BulkTargetRow).where(BulkTargetRow.run_id == run_id))
        return list(rows.scalars())


async def _audits() -> list[AuditRow]:
    async with get_sessionmaker()() as s:
        return list((await s.execute(select(AuditRow).where(AuditRow.check_id == CHECK))).scalars())


def _assert_counts_match_history(run: dict) -> None:
    rows = _run(_target_rows(run["id"]))
    history = Counter(r.state for r in rows)
    assert {k: v for k, v in run["summary"].items() if v} == dict(history)
    assert run["total"] == len(rows)


def test_the_mixed_batch(world: dict[tuple[str, str], FakeGitHub]) -> None:
    with _client() as client:
        _run(_seed())
        r = client.post(
            f"/api/v1/checks/{CHECK}/bulk-plans",
            json={"connection_ids": ["acme", "beta", "gamma", "ro"]},
        )
        assert r.status_code == 200, r.text
        plan = r.json()
        run_id = plan["id"]
        by = _by(plan)

        # -- the plan: every connection-scoped target, with its exact change or its reason
        assert plan["status"] == "planned" and plan["planned_by"] == "local-operator"
        assert len(by) == 8  # three `api` repos are three distinct targets
        included = {k for k, t in by.items() if t["disposition"] == "included"}
        assert included == {("acme", "api"), ("acme", "svc"), ("beta", "api"), ("gamma", "api")}
        reasons = {k: t["exclusion_reason"] for k, t in by.items() if k not in included}
        assert reasons == {
            ("acme", "docs"): "suppressed",
            ("acme", "late"): "not_failing",
            ("beta", "web"): "pr_already_open",
            ("ro", "api"): "read_only",
        }
        assert by[("beta", "web")]["pr_url"].endswith("/beta/web/pull/12")
        assert by[("ro", "api")]["deep_link_url"].startswith("https://github.com/ro/api")
        assert by[("acme", "docs")]["detail"] == "documentation-only repository"
        for key in included:
            t = by[key]
            assert t["plan"]["path"] == "SECURITY.md" and t["plan"]["branch"] == f"hangar/{CHECK}"
            assert t["plan"]["diff"] and t["plan_digest"].startswith("sha256:")
        assert by[("acme", "api")]["plan_digest"] != "" and plan["can_confirm"] is True
        # Planning wrote nothing anywhere and audited nothing.
        assert all(f.writes == [] for f in world.values())
        assert _run(_audits()) == []
        # Excluded-before-preview targets cost no provider request at all.
        for key in (("acme", "docs"), ("acme", "late"), ("ro", "api")):
            assert world[key].requests == []

        # -- between plan and confirm: a grant is revoked, a new repo starts failing, and the
        #    provider will time out after accepting acme/svc's PR.
        world[("gamma", "api")].revoked = True
        world[("acme", "svc")].timeout_after_pr = True

        async def _late_fails() -> None:
            async with get_sessionmaker()() as s:
                await s.execute(
                    update(RepoRow)
                    .where(RepoRow.connection_id == "acme", RepoRow.id == "late")
                    .values(fails=[CHECK])
                )
                await s.commit()

        _run(_late_fails())

        r = client.post(f"/api/v1/bulk-runs/{run_id}/confirm")
        assert r.status_code == 202, r.text
        run = _wait(client, run_id)
        by = _by(run)
        assert run["status"] == "completed"
        assert (by[("acme", "api")]["state"], by[("acme", "api")]["outcome"]) == (
            "succeeded",
            "pr_opened",
        )
        assert by[("acme", "api")]["pr_url"] == "https://github.com/acme/api/pull/77"
        assert by[("beta", "api")]["pr_url"] == "https://github.com/beta/api/pull/77"
        assert (by[("acme", "svc")]["state"], by[("acme", "svc")]["outcome"]) == (
            "failed",
            "timeout",
        )
        assert "may have accepted" in by[("acme", "svc")]["detail"]
        assert (by[("gamma", "api")]["state"], by[("gamma", "api")]["outcome"]) == (
            "failed",
            "permission_denied",
        )
        assert run["summary"]["succeeded"] == 2 and run["summary"]["failed"] == 2
        assert run["can_retry"] is True
        # The repo that matched only after the plan was frozen received nothing.
        assert world[("acme", "late")].requests == []
        assert by[("acme", "late")]["state"] == "excluded"
        # The timed-out PR exists exactly once on the provider.
        assert [p["number"] for p in world[("acme", "svc")].pulls] == [77]

        # -- retry: ONLY the failed targets run again
        r = client.post(f"/api/v1/bulk-runs/{run_id}/retry")
        assert r.status_code == 202, r.text
        run = _wait(client, run_id)
        by = _by(run)
        svc = by[("acme", "svc")]
        assert (svc["state"], svc["outcome"]) == ("succeeded", "pr_already_open")
        assert svc["pr_url"] == "https://github.com/acme/svc/pull/77" and svc["attempts"] == 2
        assert [p["number"] for p in world[("acme", "svc")].pulls] == [77]  # no second PR
        assert by[("acme", "api")]["attempts"] == 1  # succeeded targets never re-run
        assert by[("gamma", "api")]["outcome"] == "permission_denied"  # still revoked

        # The grant is restored; the next retry fixes gamma — and only gamma runs.
        world[("gamma", "api")].revoked = False
        before = {k: len(f.writes) for k, f in world.items()}
        assert client.post(f"/api/v1/bulk-runs/{run_id}/retry").status_code == 202
        run = _wait(client, run_id)
        by = _by(run)
        assert by[("gamma", "api")]["outcome"] == "pr_opened"
        changed = {k for k, f in world.items() if len(f.writes) != before[k]}
        assert changed == {("gamma", "api")}
        assert run["can_retry"] is False and run["summary"]["succeeded"] == 4

        # -- zero out-of-scope changes, no duplicate corrections
        for key, fake in world.items():
            assert fake.violations == [], (key, fake.violations)
            assert all(w[1] != "main" for w in fake.writes if w[0] == "create_ref")
            for verb, _, body in fake.writes:
                if verb == "put_file":
                    assert body["branch"] == f"hangar/{CHECK}"
            created = [w for w in fake.writes if w[0] == "create_pr"]
            if key in included:
                opened = [p for p in fake.pulls if p["state"] == "open"]
                assert len(opened) == 1, (key, fake.pulls)
            else:
                assert fake.writes == [] and created == [], key

        # -- attributable and redacted, for every attempted target
        audits = {a.id: a for a in _run(_audits())}
        for key in included:
            t = by[key]
            assert t["actor"] == "local-operator" and t["finished_at"] and t["attempts"] >= 1
            assert t["audit_id"] in audits, key
            assert audits[t["audit_id"]].actor == "local-operator"
        svc_audits = [a for a in audits.values() if a.repo_id == "svc"]
        assert [a.outcome for a in svc_audits] == ["failed", "pr_open"]
        assert svc_audits[1].pr_url == "https://github.com/acme/svc/pull/77"
        everything = [str(t.get("detail")) for t in run["targets"]] + [
            a.result for a in audits.values()
        ]
        for token in TOKENS.values():
            assert not any(token in text for text in everything)

        _assert_counts_match_history(run)
        listed = client.get("/api/v1/bulk-runs").json()["runs"]
        assert listed[0]["id"] == run_id and listed[0]["summary"] == run["summary"]

    # -- after a restart, the history and its counts are unchanged
    with _client() as client:
        again = client.get(f"/api/v1/bulk-runs/{run_id}").json()
        assert again["summary"] == run["summary"] and again["status"] == "completed"
        _assert_counts_match_history(again)

        # -- after a connection is removed, too; its rows keep the label recorded at plan time
        async def _remove() -> None:
            async with get_sessionmaker()() as s:
                await repo_store.delete_connection(s, "beta")

        _run(_remove())
        after = client.get(f"/api/v1/bulk-runs/{run_id}").json()
        assert after["summary"] == run["summary"]
        beta = _by(after)[("beta", "api")]
        assert beta["connection_label"] == "gh:beta" and beta["state"] == "succeeded"
        _assert_counts_match_history(after)
