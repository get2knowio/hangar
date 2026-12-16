"""Spec 012 SC-002: an agent fix PR through the REAL GitHub adapter against a faked API.

A live GitHub connection (stored, encrypted credential) is served by the real adapter and its
real HTTP client against the stateful respx fake spec 009 uses. The agent previews, then
opens, exactly the reviewed change: from a review branch, never touching the default branch,
audited with the agent token's id. A head that moves invalidates the binding, before or after
the plan was issued, and nothing is written.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
import respx
from sqlalchemy import select

from hangar.domain.checks import all_checks
from hangar.persistence.crypto import encrypt
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AgentFixRequestRow, AuditRow, ConnectionRow, RepoRow
from tests.integration.agent_support import agent_app, bearer, issue, run
from tests.integration.remediation_fakes import GITHUB_API, FakeGitHub

CONN, REPO, CHECK = "acme", "api", "security_md"
WRITE_CAPS = ["read_files", "read_settings", "write_settings", "open_pull_request", "deep_link"]


async def _seed(revision: str | None, check: str = CHECK) -> None:
    async with get_sessionmaker()() as s:
        s.add(
            ConnectionRow(
                id=CONN, label="gh:acme", provider_type="github", scope="org", auth_mode="pat",
                owner="acme", base_url="https://github.com", is_demo=False,
                granted_capabilities=WRITE_CAPS, credential_ciphertext=encrypt("ghp_agent_test"),
                created_at=datetime.now(UTC),
            )
        )  # fmt: skip
        await s.flush()
        s.add(
            RepoRow(
                id=REPO, connection_id=CONN, description="", default_branch="main",
                fails=[check], unknowns=[], evaluated=[c.id for c in all_checks()],
                last_evaluated_at=datetime.now(UTC), alerts={}, pull_requests=[],
                observed_revision=revision,
            )
        )  # fmt: skip
        await s.commit()


@pytest.fixture
def world(monkeypatch) -> Iterator[tuple]:
    fake = FakeGitHub(owner="acme", name=REPO)
    with (
        respx.mock(base_url=GITHUB_API, assert_all_called=False) as mock,
        agent_app(monkeypatch, HANGAR_AGENT_FIX_PR="true") as client,
    ):
        fake.install(mock)
        yield client, fake


def _token(client) -> tuple[str, dict]:
    return issue(
        client,
        [CONN],
        scopes=["findings:read", "fix:pr"],
        repos=[{"connection_id": CONN, "repo_id": REPO}],
        days=7,
    )


def _plan(client, token, check: str = CHECK) -> dict:
    ev = client.get(f"/api/v1/agent/repos/{CONN}/{REPO}/findings", headers=bearer(token))
    assert ev.status_code == 200, ev.text
    r = client.get(
        f"/api/v1/agent/repos/{CONN}/{REPO}/checks/{check}/plan",
        params={"evaluation_id": ev.json()["evaluation_id"]},
        headers=bearer(token),
    )
    assert r.status_code == 200, r.text
    return r.json()


def _open(client, token, plan_id):
    return client.post(
        f"/api/v1/agent/repos/{CONN}/{REPO}/checks/{CHECK}/fix-pr",
        json={"plan_id": plan_id},
        headers=bearer(token),
    )


async def _rows(model) -> list:
    async with get_sessionmaker()() as s:
        return list((await s.execute(select(model))).scalars())


def test_the_agent_opens_exactly_the_reviewed_pr_from_a_review_branch(world) -> None:
    client, fake = world
    base = fake.base_sha
    run(_seed(base))
    token, info = _token(client)

    p = _plan(client, token)
    assert p["plan_id"], p["plan_id_unavailable_reason"]
    change = p["proposed_change"]
    assert change["base_revision"] == base and change["simulated"] is False
    assert change["branch"] == f"hangar/{CHECK}" and change["path"] == "SECURITY.md"
    operator = client.get(f"/api/v1/repos/{CONN}/{REPO}/checks/{CHECK}/remediation-preview")
    assert p["diff_preview"] == operator.json()["diff"]
    assert fake.writes == []  # previewing wrote nothing

    r = _open(client, token, p["plan_id"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "opened" and body["simulated"] is False
    assert body["branch"] == f"hangar/{CHECK}"
    assert body["pr_url"] == f"https://github.com/acme/{REPO}/pull/{body['pr_number']}"
    assert [w[0] for w in fake.writes] == ["create_ref", "put_file", "create_pr"]
    assert fake.violations == []  # no default-branch write, no ref update/delete, no force
    assert fake.branches["main"] == base  # the default branch never moved
    # What landed on the review branch is exactly the previewed content.
    written = fake.text(f"hangar/{CHECK}", "SECURITY.md")
    assert written
    added = [
        ln[1:]
        for ln in p["diff_preview"].splitlines()
        if ln.startswith("+") and not ln.startswith("+++")
    ]
    assert added == written.splitlines()
    audits = [a for a in run(_rows(AuditRow)) if a.check_id == CHECK]
    assert [(a.actor, a.outcome) for a in audits] == [(f"agent:{info['id']}", "pr_opened")]

    # A replay is answered from the record: no provider call at all.
    seen = len(fake.requests)
    again = _open(client, token, p["plan_id"]).json()
    assert again["replayed"] is True and again["pr_url"] == body["pr_url"]
    assert len(fake.requests) == seen


def test_a_head_that_moved_before_the_plan_yields_no_plan_id(world) -> None:
    client, fake = world
    run(_seed(fake.base_sha))
    fake.commit("main", {"README.md": "a newer commit\n"})
    token, _ = _token(client)
    p = _plan(client, token)
    assert p["plan_id"] is None
    assert p["plan_id_unavailable_reason"].startswith("revision_moved:")
    assert p["diff_preview"]  # the real diff at the live head is still shown
    assert fake.writes == []


def test_a_head_that_moves_after_the_plan_refuses_and_writes_nothing(world) -> None:
    client, fake = world
    run(_seed(fake.base_sha))
    token, _ = _token(client)
    plan_id = _plan(client, token)["plan_id"]
    assert plan_id
    fake.commit("main", {"README.md": "landed after the review\n"})

    r = _open(client, token, plan_id)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "plan_changed"
    assert fake.writes == [] and fake.violations == []
    assert [a for a in run(_rows(AuditRow)) if a.check_id == CHECK] == []
    assert [q.status for q in run(_rows(AgentFixRequestRow))] == ["plan_changed"]


def test_an_unknown_evaluated_revision_cannot_be_bound(world) -> None:
    client, fake = world
    run(_seed(None))
    token, _ = _token(client)
    p = _plan(client, token)
    assert p["plan_id"] is None and p["diff_preview"] is None
    assert p["plan_id_unavailable_reason"].startswith("revision_unavailable:")
    assert fake.requests == []  # refused before any provider read


def test_a_preview_hangar_had_to_redact_is_never_offered_for_approval(world) -> None:
    """Review finding: the plan digest covers the real bytes, so a diff shown with a secret
    redacted (or control characters replaced) is not the change that would be written. No
    plan_id is issued for it."""
    client, fake = world
    secret = "ghp_" + "S" * 36
    config = (
        "version: 2\nupdates:\n  - package-ecosystem: npm\n    directory: /\n"
        f"    schedule:\n      interval: daily  # {secret}\n"
    )
    base = fake.commit("main", {".github/dependabot.yml": config})
    run(_seed(base, "cooldown"))
    token, _ = _token(client)

    p = _plan(client, token, "cooldown")
    assert p["proposed_change"]["path"] == ".github/dependabot.yml", p
    assert "[redacted]" in p["diff_preview"] and secret not in p["diff_preview"]
    assert p["plan_id"] is None
    assert p["plan_id_unavailable_reason"].startswith("preview_redacted:")
    assert fake.writes == []
