"""Spec 012 (#220): approval-bound agent fix PRs over the demo provider.

Pins the binding (what a plan_id carries and what invalidates it), the write path (the
operator's own RemediationService, audited as ``agent:<token_id>``), idempotency, the durable
per-token and per-repository limits (connection-scoped), the kill switch and token issuance.
Every refusal asserts that nothing was written: no audit row, no remediation row, no
recorded attempt beyond what the refusal says.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from hangar.config import get_settings
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AgentFixRequestRow, AuditRow, RemediationRow
from hangar.services import agent_fix_pr as svc
from tests.integration.agent_support import agent_app, bearer, issue, run
from tests.integration.test_agent_findings import _add_connection, _repo

CID, RID = "gh-main", "get2know-web"
TOKENS = "/api/v1/access/agent-tokens"


@pytest.fixture
def app(monkeypatch):
    with agent_app(monkeypatch, HANGAR_AGENT_FIX_PR="true") as c:
        yield c


def _fix_token(c, repos=((CID, RID),), connections=None, days=7) -> tuple[str, dict]:
    conns = connections or sorted({cid for cid, _ in repos})
    return issue(
        c,
        conns,
        scopes=["findings:read", "fix:pr"],
        repos=[{"connection_id": a, "repo_id": b} for a, b in repos],
        days=days,
    )


def _ev(c, token, cid=CID, rid=RID) -> str:
    r = c.get(f"/api/v1/agent/repos/{cid}/{rid}/findings", headers=bearer(token))
    assert r.status_code == 200, r.text
    return r.json()["evaluation_id"]


def _plan(c, token, check="security_md", cid=CID, rid=RID) -> dict:
    r = c.get(
        f"/api/v1/agent/repos/{cid}/{rid}/checks/{check}/plan",
        params={"evaluation_id": _ev(c, token, cid, rid)},
        headers=bearer(token),
    )
    assert r.status_code == 200, r.text
    return r.json()


def _open(c, token, plan_id, check="security_md", cid=CID, rid=RID):
    return c.post(
        f"/api/v1/agent/repos/{cid}/{rid}/checks/{check}/fix-pr",
        json={"plan_id": plan_id},
        headers=bearer(token),
    )


async def _counts() -> tuple[int, int, int]:
    async with get_sessionmaker()() as s:
        # Only rows this suite's agents could write (the demo seed carries its own history).
        audits = await s.scalar(
            select(func.count()).select_from(AuditRow).where(AuditRow.actor.like("agent:%"))
        )
        rems = await s.scalar(select(func.count()).select_from(RemediationRow))
        reqs = await s.scalar(select(func.count()).select_from(AgentFixRequestRow))
        return int(audits or 0), int(rems or 0), int(reqs or 0)


async def _requests() -> list[AgentFixRequestRow]:
    async with get_sessionmaker()() as s:
        rows = await s.execute(select(AgentFixRequestRow).order_by(AgentFixRequestRow.requested_at))
        return list(rows.scalars())


async def _audits(check: str) -> list[AuditRow]:
    async with get_sessionmaker()() as s:
        rows = await s.execute(select(AuditRow).where(AuditRow.check_id == check))
        return list(rows.scalars())


def _code(r) -> str:
    return r.json()["detail"]["code"]


def _reissue(plan_id: str, **changes) -> str:
    """Re-sign a binding with this process's key (only a test can do this)."""
    b = svc.decode_plan_id(plan_id)
    assert b is not None
    return svc.encode_plan_id(dataclasses.replace(b, **changes))


# ============================================================================ binding
def test_a_fix_pr_token_gets_the_exact_preview_and_a_bound_plan_id(app) -> None:
    token, info = _fix_token(app)
    p = _plan(app, token)
    assert p["plan_id"] and p["plan_id"].startswith("fp1.")
    assert p["plan_id_unavailable_reason"] is None
    assert p["plan_expires_at"]
    change = p["proposed_change"]
    assert change["path"] == "SECURITY.md" and change["simulated"] is True
    assert change["plan_digest"].startswith("sha256:")
    # The diff is the operator's preview of the same check (the spec-009 path), sanitized.
    operator = app.get(f"/api/v1/repos/{CID}/{RID}/checks/security_md/remediation-preview")
    assert operator.status_code == 200
    assert p["diff_preview"] == operator.json()["diff"]
    assert change["plan_digest"] == operator.json()["plan_digest"]
    binding = svc.decode_plan_id(p["plan_id"])
    assert binding is not None
    assert (binding.token_id, binding.connection_id, binding.repo_id, binding.check_id) == (
        info["id"],
        CID,
        RID,
        "security_md",
    )
    assert binding.evaluation_id == p["evaluation_id"]
    assert binding.plan_digest == change["plan_digest"]


def test_a_read_token_gets_no_preview_and_a_reason(app) -> None:
    token, _ = issue(app, [CID])
    p = _plan(app, token)
    assert p["plan_id"] is None and p["diff_preview"] is None and p["proposed_change"] is None
    assert p["plan_id_unavailable_reason"].startswith("scope_required:")
    assert p["diff_preview_unavailable_reason"].startswith("scope_required:")


@pytest.mark.parametrize(
    ("check", "cid", "rid", "code"),
    [
        ("two_fa", CID, RID, "operator_handoff"),  # a provider page, not a PR
        ("license", CID, RID, "not_failing"),  # passes on get2know-web
        ("license", "gitea", "lan-dns", "read_only_connection"),  # gitea demo is read-only
    ],
)
def test_ineligible_findings_get_no_plan_id_with_a_specific_reason(app, check, cid, rid, code):
    token, _ = _fix_token(app, repos=((cid, rid),))
    p = _plan(app, token, check, cid, rid)
    assert p["plan_id"] is None
    assert p["plan_id_unavailable_reason"].startswith(code + ":")


def test_the_switch_off_withholds_plans_and_refuses_existing_tokens(app) -> None:
    token, _ = _fix_token(app)
    plan_id = _plan(app, token)["plan_id"]
    who = app.get("/api/v1/agent/whoami", headers=bearer(token)).json()
    assert "hangar_open_fix_pr" in who["tools"]

    get_settings().agent_fix_pr = False
    p = _plan(app, token)
    assert p["plan_id"] is None
    assert p["plan_id_unavailable_reason"].startswith("agent_writes_disabled:")
    r = _open(app, token, plan_id)
    assert r.status_code == 403 and _code(r) == "agent_writes_disabled"
    who = app.get("/api/v1/agent/whoami", headers=bearer(token)).json()
    assert "hangar_open_fix_pr" not in who["tools"]
    assert run(_counts()) == (0, 0, 0)


def test_preview_reads_are_bounded_per_token(app, monkeypatch) -> None:
    monkeypatch.setattr(svc.preview_limiter, "limit", 1)
    token, _ = _fix_token(app)
    assert _plan(app, token)["plan_id"]
    p = _plan(app, token)
    assert p["plan_id"] is None
    assert p["plan_id_unavailable_reason"].startswith("preview_rate_limited:")


# ============================================================================ opening
def test_opening_uses_the_operator_path_and_audits_the_token(app) -> None:
    token, info = _fix_token(app)
    plan_id = _plan(app, token)["plan_id"]
    r = _open(app, token, plan_id)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "simulated" and body["simulated"] is True
    assert body["replayed"] is False and body["pr_url"]
    assert "hangar_verify_fix" in body["guidance"]
    audits = run(_audits("security_md"))
    assert [(a.actor, a.outcome) for a in audits] == [(f"agent:{info['id']}", "simulated")]
    reqs = run(_requests())
    assert [(q.status, q.token_id, q.audit_id) for q in reqs] == [
        ("simulated", info["id"], audits[0].id)
    ]
    # The finding is now a pending Hangar PR, exactly as after an operator's click.
    f = app.get(
        f"/api/v1/agent/repos/{CID}/{RID}/findings",
        params={"determinations": "pending"},
        headers=bearer(token),
    ).json()
    assert [x["check_id"] for x in f["findings"]] == ["security_md"]


def test_the_same_plan_id_returns_the_recorded_result_and_writes_nothing(app) -> None:
    token, _ = _fix_token(app)
    plan_id = _plan(app, token)["plan_id"]
    first = _open(app, token, plan_id).json()
    before = run(_counts())
    again = _open(app, token, plan_id)
    assert again.status_code == 200, again.text
    second = again.json()
    assert second["replayed"] is True
    assert (second["request_id"], second["pr_url"]) == (first["request_id"], first["pr_url"])
    assert run(_counts()) == before


def test_a_changed_evaluation_refuses_an_older_plan(app) -> None:
    token, _ = _fix_token(app)
    security = _plan(app, token, "security_md")["plan_id"]
    templates = _plan(app, token, "templates")["plan_id"]
    assert _open(app, token, security).status_code == 200
    before = run(_counts())
    r = _open(app, token, templates, "templates")  # the overlay changed the evaluation
    assert r.status_code == 409 and _code(r) == "stale_evaluation"
    assert r.json()["detail"]["current_evaluation_id"]
    assert run(_counts()) == before
    # A fresh plan for the same check is honoured.
    assert (
        _open(app, token, _plan(app, token, "templates")["plan_id"], "templates").status_code == 200
    )


@pytest.mark.parametrize(
    ("changes", "status", "code"),
    [
        ({"policy_version": "pv_other"}, 409, "policy_changed"),
        ({"observed_revision": "a" * 40}, 409, "revision_changed"),
        ({"expires_at": 1}, 409, "plan_expired"),
        ({"token_id": "at_000000000000"}, 422, "invalid_plan"),
        ({"plan_digest": "sha256:" + "0" * 64}, 409, "plan_changed"),
    ],
)
def test_a_binding_that_no_longer_matches_writes_nothing(app, changes, status, code) -> None:
    token, _ = _fix_token(app)
    plan_id = _reissue(_plan(app, token)["plan_id"], **changes)
    r = _open(app, token, plan_id)
    assert r.status_code == status and _code(r) == code, r.text
    audits, rems, _ = run(_counts())
    assert (audits, rems) == (0, 0)
    assert all(q.status in ("plan_changed",) for q in run(_requests()))


def test_forged_and_transplanted_plan_ids_are_refused(app) -> None:
    token, _ = _fix_token(app, repos=((CID, RID), (CID, "dotfiles")))
    other, _ = _fix_token(app)
    plan_id = _plan(app, token)["plan_id"]
    prefix, body, mac = plan_id.split(".")
    tampered = f"{prefix}.{body}.{'A' if mac[0] != 'A' else 'B'}{mac[1:]}"
    for bad in (tampered, "fp1.e30.AAAA", "not-a-plan", plan_id + "x"):
        r = _open(app, token, bad)
        assert r.status_code == 422 and _code(r) == "invalid_plan", bad
    r = _open(app, other, plan_id)  # another token's plan
    assert r.status_code == 422 and _code(r) == "invalid_plan"
    r = _open(app, token, plan_id, "security_md", CID, "dotfiles")  # another repository
    assert r.status_code == 422 and _code(r) == "invalid_plan"
    r = _open(app, token, plan_id, "templates")  # another check
    assert r.status_code == 422 and _code(r) == "invalid_plan"
    assert run(_counts()) == (0, 0, 0)


def test_a_finding_that_no_longer_fails_is_not_fixable(app) -> None:
    token, _ = _fix_token(app)
    ev = _ev(app, token)
    p = _plan(app, token)
    # Bind a passing check to the current evaluation: the MAC is valid, the target is not.
    forged = _reissue(p["plan_id"], check_id="license", evaluation_id=ev)
    r = _open(app, token, forged, "license")
    assert r.status_code == 409 and _code(r) == "not_fixable"
    assert run(_counts()) == (0, 0, 0)


def test_scope_and_inventory_are_enforced(app) -> None:
    read_token, _ = issue(app, [CID])
    fix_token, _ = _fix_token(app)
    plan_id = _plan(app, fix_token)["plan_id"]
    r = _open(app, read_token, plan_id)
    assert r.status_code == 403 and _code(r) == "missing_scope"
    r = _open(app, fix_token, plan_id, "security_md", CID, "dotfiles")  # not in the token's list
    assert r.status_code == 404 and _code(r) == "repo_not_found"
    assert run(_counts()) == (0, 0, 0)


def test_a_request_in_flight_is_not_duplicated_and_a_stale_one_is_abandoned(app) -> None:
    token, info = _fix_token(app)
    plan_id = _plan(app, token)["plan_id"]

    async def put(age: timedelta) -> None:
        async with get_sessionmaker()() as s:
            s.add(
                AgentFixRequestRow(
                    id="fx_inflight0000",
                    token_id=info["id"],
                    connection_id=CID,
                    repo_id=RID,
                    check_id="security_md",
                    plan_hash=svc.plan_hash(plan_id),
                    status="in_progress",
                    requested_at=datetime.now(UTC) - age,
                )
            )
            await s.commit()

    run(put(timedelta(seconds=5)))
    r = _open(app, token, plan_id)
    assert r.status_code == 409 and _code(r) == "fix_in_progress"
    assert run(_counts())[:2] == (0, 0)

    async def age_it() -> None:
        async with get_sessionmaker()() as s:
            row = await s.get(AgentFixRequestRow, "fx_inflight0000")
            assert row is not None
            row.requested_at = datetime.now(UTC) - timedelta(minutes=20)
            await s.commit()

    run(age_it())
    r = _open(app, token, plan_id)
    assert r.status_code == 200, r.text
    statuses = sorted(q.status for q in run(_requests()))
    assert statuses == ["abandoned", "simulated"]


# ============================================================================= limits
def test_the_per_repository_limit_counts_all_agent_attempts(app, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "agent_fix_pr_per_repo_hourly", 1)
    token, _ = _fix_token(app)
    assert _open(app, token, _plan(app, token, "security_md")["plan_id"]).status_code == 200
    r = _open(app, token, _plan(app, token, "templates")["plan_id"], "templates")
    assert r.status_code == 429 and _code(r) == "fix_pr_limit"
    assert 1 <= r.json()["detail"]["retry_after_seconds"] <= 3601
    assert r.headers["Retry-After"]
    assert len(run(_audits("templates"))) == 0


def test_the_per_token_limit_spans_repositories(app, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "agent_fix_pr_per_token_daily", 1)
    token, _ = _fix_token(app, repos=((CID, RID), (CID, "dotfiles")))
    assert _open(app, token, _plan(app, token)["plan_id"]).status_code == 200
    p = _plan(app, token, "security_md", CID, "dotfiles")
    r = _open(app, token, p["plan_id"], "security_md", CID, "dotfiles")
    assert r.status_code == 429 and _code(r) == "fix_pr_limit"
    # Another token is not charged for this one's attempts.
    other, _ = _fix_token(app, repos=((CID, "dotfiles"),))
    p = _plan(app, other, "security_md", CID, "dotfiles")
    assert _open(app, other, p["plan_id"], "security_md", CID, "dotfiles").status_code == 200


def test_same_named_repositories_on_two_connections_have_separate_limits(app, monkeypatch) -> None:
    run(_add_connection("acme", "acme", [_repo("api", fails=["security_md"])]))
    run(_add_connection("beta", "beta", [_repo("api", fails=["security_md"])]))
    monkeypatch.setattr(get_settings(), "agent_fix_pr_per_repo_hourly", 1)
    token, _ = _fix_token(app, repos=(("acme", "api"), ("beta", "api")))
    a = _plan(app, token, "security_md", "acme", "api")
    b = _plan(app, token, "security_md", "beta", "api")
    assert a["plan_id"] != b["plan_id"]
    # A plan for acme/api cannot open beta/api.
    r = _open(app, token, a["plan_id"], "security_md", "beta", "api")
    assert r.status_code == 422 and _code(r) == "invalid_plan"
    assert _open(app, token, a["plan_id"], "security_md", "acme", "api").status_code == 200
    assert _open(app, token, b["plan_id"], "security_md", "beta", "api").status_code == 200
    reqs = run(_requests())
    assert sorted((q.connection_id, q.repo_id) for q in reqs) == [("acme", "api"), ("beta", "api")]


# ============================================================================= tokens
def test_fix_pr_tokens_are_operator_issued_narrow_and_short_lived(monkeypatch) -> None:
    with agent_app(monkeypatch) as c:  # the switch is off
        listing = c.get(TOKENS).json()
        assert listing["agent_fix_pr_enabled"] is False
        assert "fix:pr" not in listing["scopes_available"]
        r = c.post(
            TOKENS,
            json={
                "name": "x",
                "connection_ids": [CID],
                "repos": [{"connection_id": CID, "repo_id": RID}],
                "scopes": ["fix:pr"],
            },
        )
        assert r.status_code == 409

    with agent_app(monkeypatch, HANGAR_AGENT_FIX_PR="true") as c:
        listing = c.get(TOKENS).json()
        assert listing["agent_fix_pr_enabled"] is True
        assert listing["fix_pr_max_expiry_days"] == 30
        assert "fix:pr" in listing["scopes_available"]
        base = {"name": "x", "connection_ids": [CID], "scopes": ["fix:pr"]}
        assert c.post(TOKENS, json=base).status_code == 422  # no repository list
        repos = [{"connection_id": CID, "repo_id": RID}]
        assert (
            c.post(TOKENS, json={**base, "repos": repos, "expires_in_days": 31}).status_code == 422
        )
        _, info = _fix_token(c, days=30)
        assert info["scopes"] == ["findings:read", "fix:pr"]
        assert info["repos"] == repos
        codes = [w["code"] for w in c.get("/api/v1/access").json()["warnings"]]
        assert "agent-fix-pr" in codes


# ============================================================================ over /mcp
def test_the_mcp_tool_opens_the_same_bound_pr_as_the_rest_route(app) -> None:
    """Spec 012 over spec 016's in-app /mcp: the tool is listed only for a fix:pr token while
    the switch is on, calls the same service as the REST route, and replays a used plan_id."""
    from tests.integration.test_mcp_http import call, err, ok, tools_list

    token, info = _fix_token(app)
    assert "hangar_open_fix_pr" in tools_list(app, token)
    read_token, _ = issue(app, [CID], scopes=["findings:read"])
    assert "hangar_open_fix_pr" not in tools_list(app, read_token)

    plan_id = _plan(app, token)["plan_id"]
    args = {"connection_id": CID, "repo_id": RID, "check_id": "security_md", "plan_id": plan_id}
    first = ok(call(app, token, "hangar_open_fix_pr", args))
    assert first["status"] == "simulated" and first["replayed"] is False and first["pr_url"]
    audits = run(_audits("security_md"))
    assert [(a.actor, a.outcome) for a in audits] == [(f"agent:{info['id']}", "simulated")]

    before = run(_counts())
    again = ok(call(app, token, "hangar_open_fix_pr", args))
    assert again["replayed"] is True and again["request_id"] == first["request_id"]
    assert run(_counts()) == before

    # The switch is read on every call: off, the tool disappears and a call writes nothing.
    get_settings().agent_fix_pr = False
    assert "hangar_open_fix_pr" not in tools_list(app, token)
    assert err(call(app, token, "hangar_open_fix_pr", args))["code"] == "agent_writes_disabled"
    assert run(_counts()) == before


def test_a_check_that_stops_applying_gets_no_plan_and_its_pr_is_refused(app) -> None:
    """Spec 018: a not-applicable check has nothing to fix — no plan_id, and a plan issued
    before the operator's override is refused with nothing written. The override changes the
    repository's evaluation, so the stale plan is refused ``stale_evaluation`` (review finding
    3: the evaluation id moves with an override) before the not-fixable guard is reached."""
    token, _ = _fix_token(app)
    plan_id = _plan(app, token)["plan_id"]
    assert plan_id
    r = app.post(
        "/api/v1/applicability/overrides",
        json={
            "check_id": "security_md",
            "decision": "not_applicable",
            "reason": "Policy lives in the org .github repo",
            "repos": [{"connection_id": CID, "repo_id": RID}],
        },
    )
    assert r.status_code == 200, r.text
    p = _plan(app, token)
    assert p["observed"]["determination"] == "not_applicable"
    assert p["plan_id"] is None and p["plan_id_unavailable_reason"].startswith("not_applicable:")
    assert p["suggested_steps"] and p["suggested_steps"][0].startswith(
        "This check does not apply to this repository"
    )
    assert p["prerequisites"] == [] and p["handoff"]["to_operator"] is True
    r = _open(app, token, plan_id)
    assert r.status_code == 409 and _code(r) == "stale_evaluation", r.text
    assert r.json()["detail"]["current_evaluation_id"] == p["evaluation_id"]
    assert run(_counts()) == (0, 0, 0)
