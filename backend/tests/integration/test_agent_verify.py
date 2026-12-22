"""hangar_verify_fix: bounded, honest single-repo re-evaluation (spec 008 US4).

The load-bearing rule: a recorded remediation or a "mark merged" click is NOT a pass. Only a
fresh provider read, evaluated without the remediation overlay, may report ``verified``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

import hangar.providers.registry as registry
from hangar.domain.checks import all_checks
from hangar.domain.models import Repo
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AgentVerificationRow, ConnectionRow, RepoRow
from hangar.services import verification as verification_mod
from tests.integration.agent_support import agent_app, bearer, issue, run

VERIFY = ["findings:read", "verify"]


class FakeProvider:
    """A provider whose next read is scripted by the test."""

    provider_type = "github"
    default_auth_mode = "demo"

    def __init__(self, mutate=None, exc: BaseException | None = None, none: bool = False):
        self.mutate = mutate
        self.exc = exc
        self.none = none
        self.calls = 0

    async def interrogate(self, connection, repo_ref, *, previous=None):
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        if self.none:
            return None
        assert previous is not None
        fresh = previous.model_copy(deep=True)
        fresh.last_evaluated_at = datetime.now(UTC)
        if self.mutate:
            self.mutate(fresh)
        return fresh


@pytest.fixture
def app(monkeypatch):
    with agent_app(monkeypatch) as c:
        yield c


def _use(monkeypatch, provider: FakeProvider) -> FakeProvider:
    monkeypatch.setattr(registry, "provider_for", lambda connection: provider)
    return provider


def _verify(c, token, cid, rid, checks, **extra):
    return c.post(
        f"/api/v1/agent/repos/{cid}/{rid}/verifications",
        json={"check_ids": checks, **extra},
        headers=bearer(token),
    )


def _poll(c, token, vid):
    return c.get(f"/api/v1/agent/verifications/{vid}", headers=bearer(token))


def _fixed(*ids: str):
    def mutate(repo: Repo) -> None:
        repo.fails = [f for f in repo.fails if f not in ids]

    return mutate


def _ui_det(c, cid, rid, check) -> str:
    detail = c.get(f"/api/v1/repos/{cid}/{rid}").json()
    return next(
        x["determination"] for g in detail["check_groups"] for x in g["checks"] if x["id"] == check
    )


def test_a_fresh_passing_read_is_verified_and_the_ui_agrees(app, monkeypatch) -> None:
    fake = _use(monkeypatch, FakeProvider(_fixed("security_md")))
    token, _ = issue(app, ["gh-main"], scopes=VERIFY)
    r = _verify(app, token, "gh-main", "get2know-web", ["security_md"])
    assert r.status_code == 202, r.text
    vid = r.json()["verification_id"]
    v = _poll(app, token, vid).json()
    assert fake.calls == 1
    assert (v["status"], v["outcome"], v["fresh_snapshot"]) == ("completed", "verified", True)
    check = v["checks"][0]
    assert check["before"]["determination"] == "fail"
    assert check["after"]["determination"] == "verified_pass"
    assert check["verdict"] == "verified_pass"
    assert "security_md" not in v["remaining_failures"]
    assert v["simulated"] is True  # demo connection: honest about the read being simulated
    assert "simulated" in v["guidance"]
    assert _ui_det(app, "gh-main", "get2know-web", "security_md") == "verified_pass"
    # Polling reads the stored result; it never triggers another provider read.
    _poll(app, token, vid)
    assert fake.calls == 1


def test_mark_merged_without_a_passing_read_is_not_verified(app, monkeypatch) -> None:
    """The overlay says remediated; the fresh read still fails -> not_verified, never pass."""
    app.post(
        "/api/v1/repos/gh-main/get2know-web/checks/security_md/remediate",
        json={"kind": "config_pr"},
    )
    assert (
        app.post("/api/v1/repos/gh-main/get2know-web/checks/security_md/merge").status_code == 200
    )
    assert _ui_det(app, "gh-main", "get2know-web", "security_md") == "remediated"
    _use(monkeypatch, FakeProvider())  # nothing actually changed upstream
    token, _ = issue(app, ["gh-main"], scopes=VERIFY)
    vid = _verify(app, token, "gh-main", "get2know-web", ["security_md"]).json()["verification_id"]
    v = _poll(app, token, vid).json()
    assert v["checks"][0]["before"]["determination"] == "remediated"
    assert v["checks"][0]["after"]["determination"] == "fail"
    assert v["checks"][0]["verdict"] == "still_failing"
    assert v["outcome"] == "not_verified"
    assert "security_md" in v["remaining_failures"]


def test_an_open_pr_that_has_not_landed_is_still_failing(app, monkeypatch) -> None:
    app.post(
        "/api/v1/repos/gh-main/get2know-web/checks/security_md/remediate",
        json={"kind": "config_pr"},
    )
    _use(monkeypatch, FakeProvider())
    token, _ = issue(app, ["gh-main"], scopes=VERIFY)
    vid = _verify(app, token, "gh-main", "get2know-web", ["security_md"]).json()["verification_id"]
    v = _poll(app, token, vid).json()
    assert v["checks"][0]["before"]["determination"] == "pending"
    assert v["outcome"] == "not_verified"


def test_mixed_results_report_each_check_and_never_round_up(app, monkeypatch) -> None:
    _use(monkeypatch, FakeProvider(_fixed("security_md")))
    token, _ = issue(app, ["gh-main"], scopes=VERIFY)
    vid = _verify(
        app, token, "gh-main", "get2know-web", ["security_md", "templates", "two_fa"]
    ).json()["verification_id"]
    v = _poll(app, token, vid).json()
    verdicts = {c["check_id"]: c["verdict"] for c in v["checks"]}
    assert verdicts == {
        "security_md": "verified_pass",
        "templates": "still_failing",
        "two_fa": "unknown",
    }
    assert v["outcome"] == "not_verified"


def test_an_unknown_after_the_read_is_inconclusive_not_verified(app, monkeypatch) -> None:
    def mutate(repo: Repo) -> None:
        repo.fails = [f for f in repo.fails if f != "security_md"]
        repo.unknowns = [*repo.unknowns, "security_md"]

    _use(monkeypatch, FakeProvider(mutate))
    token, _ = issue(app, ["gh-main"], scopes=VERIFY)
    vid = _verify(app, token, "gh-main", "get2know-web", ["security_md"]).json()["verification_id"]
    assert _poll(app, token, vid).json()["outcome"] == "inconclusive"


@pytest.mark.parametrize("exc", [RuntimeError("provider 502"), TimeoutError()])
def test_provider_failure_fails_and_leaves_the_snapshot_untouched(app, monkeypatch, exc) -> None:
    _use(monkeypatch, FakeProvider(exc=exc))
    token, _ = issue(app, ["gh-main"], scopes=VERIFY)
    before = app.get("/api/v1/repos/gh-main/get2know-web").json()
    vid = _verify(app, token, "gh-main", "get2know-web", ["security_md"]).json()["verification_id"]
    v = _poll(app, token, vid).json()
    assert v["status"] == "failed" and v["outcome"] is None
    assert v["error_code"] == (
        "timed_out" if isinstance(exc, TimeoutError) else "provider_unavailable"
    )
    assert v["fresh_snapshot"] is False
    assert v["checks"][0]["after"] is None and v["checks"][0]["verdict"] is None
    after = app.get("/api/v1/repos/gh-main/get2know-web").json()
    assert after["last_evaluated_at"] == before["last_evaluated_at"]


def test_no_fresh_snapshot_is_inconclusive(app, monkeypatch) -> None:
    _use(monkeypatch, FakeProvider(none=True))
    token, _ = issue(app, ["gh-main"], scopes=VERIFY)
    vid = _verify(app, token, "gh-main", "get2know-web", ["security_md"]).json()["verification_id"]
    v = _poll(app, token, vid).json()
    assert (v["outcome"], v["error_code"], v["fresh_snapshot"]) == (
        "inconclusive",
        "no_fresh_snapshot",
        False,
    )
    assert v["checks"][0]["verdict"] == "unconfirmed"


def test_a_live_connection_without_a_credential_is_never_read(app, monkeypatch) -> None:
    async def add() -> None:
        async with get_sessionmaker()() as s:
            s.add(
                ConnectionRow(
                    id="live",
                    label="gh:acme",
                    provider_type="github",
                    scope="org",
                    auth_mode="pat",
                    owner="acme",
                    base_url="https://github.com",
                    is_demo=False,
                    granted_capabilities=["read_settings"],
                    created_at=datetime.now(UTC),
                )
            )
            s.add(
                RepoRow(
                    id="api",
                    connection_id="live",
                    description="",
                    default_branch="main",
                    fails=["license"],
                    unknowns=[],
                    evaluated=[c.id for c in all_checks()],
                    last_evaluated_at=datetime.now(UTC),
                    alerts={},
                    pull_requests=[],
                )
            )
            await s.commit()

    run(add())
    token, _ = issue(app, ["live"], scopes=VERIFY)
    vid = _verify(app, token, "live", "api", ["license"]).json()["verification_id"]
    v = _poll(app, token, vid).json()
    assert (v["status"], v["error_code"], v["simulated"]) == (
        "failed",
        "credential_unavailable",
        False,
    )
    # Nothing was read, so the cooldown does not apply to the retry.
    assert _verify(app, token, "live", "api", ["license"]).status_code == 202


def test_one_verification_per_repo_at_a_time_and_a_cooldown(app, monkeypatch) -> None:
    fake = _use(monkeypatch, FakeProvider())
    token, _ = issue(app, ["gh-main"], scopes=VERIFY)
    other, _ = issue(app, ["gh-main"], scopes=VERIFY)

    async def pending() -> None:
        async with get_sessionmaker()() as s:
            s.add(
                AgentVerificationRow(
                    id="vf_pending0000001",
                    token_id="at_000000000000",
                    connection_id="gh-main",
                    repo_id="hola",
                    check_ids=["two_fa"],
                    status="pending",
                    before={"two_fa": {"determination": "fail", "unknown_reason": None}},
                    fresh_snapshot=False,
                    requested_at=datetime.now(UTC),
                )
            )
            await s.commit()

    run(pending())
    r = _verify(app, token, "gh-main", "hola", ["two_fa"])
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "verification_in_progress"
    assert "verification_id" not in r.json()["detail"]  # not this token's run

    vid = _verify(app, token, "gh-main", "dotfiles", ["license"]).json()["verification_id"]
    r = _verify(app, other, "gh-main", "dotfiles", ["license"])
    assert r.status_code == 429
    assert r.json()["detail"]["code"] == "rate_limited"
    assert "verification_id" not in r.json()["detail"]
    assert int(r.headers["Retry-After"]) >= 1
    r = _verify(app, token, "gh-main", "dotfiles", ["license"])
    assert r.json()["detail"]["verification_id"] == vid  # same token may reuse its result
    assert fake.calls == 1


def test_a_stuck_pending_run_is_abandoned_and_does_not_block_a_retry(app, monkeypatch) -> None:
    _use(monkeypatch, FakeProvider())
    token, _ = issue(app, ["gh-main"], scopes=VERIFY)

    async def stuck() -> None:
        async with get_sessionmaker()() as s:
            s.add(
                AgentVerificationRow(
                    id="vf_stuck000000001",
                    token_id="at_000000000000",
                    connection_id="gh-main",
                    repo_id="hola",
                    check_ids=["two_fa"],
                    status="pending",
                    before={"two_fa": {"determination": "fail", "unknown_reason": None}},
                    fresh_snapshot=False,
                    requested_at=datetime.now(UTC)
                    - timedelta(seconds=verification_mod.PENDING_TIMEOUT_SECONDS + 5),
                )
            )
            await s.commit()

    run(stuck())
    r = _verify(app, token, "gh-main", "hola", ["two_fa"])
    assert r.status_code == 202, r.text

    async def status() -> tuple[str, str | None]:
        async with get_sessionmaker()() as s:
            row = await s.get(AgentVerificationRow, "vf_stuck000000001")
            assert row is not None
            return row.status, row.error_code

    assert run(status()) == ("failed", "abandoned")


def test_expected_revision_cannot_be_confirmed_so_it_is_inconclusive(app, monkeypatch) -> None:
    _use(monkeypatch, FakeProvider(_fixed("security_md")))
    token, _ = issue(app, ["gh-main"], scopes=VERIFY)
    vid = _verify(
        app, token, "gh-main", "get2know-web", ["security_md"], expected_revision="a" * 40
    ).json()["verification_id"]
    v = _poll(app, token, vid).json()
    assert v["checks"][0]["verdict"] == "verified_pass"
    assert (v["outcome"], v["error_code"]) == ("inconclusive", "revision_unconfirmed")
    assert v["revision"]["expected"] == "a" * 40
    assert v["revision"]["observed"] is None and v["revision"]["status"] == "unconfirmed"
    assert v["revision"]["reason"]


def test_invalid_checks_and_foreign_verifications_are_refused(app, monkeypatch) -> None:
    _use(monkeypatch, FakeProvider())
    token, _ = issue(app, ["gh-main"], scopes=VERIFY)
    r = _verify(app, token, "gh-main", "hola", ["nope"])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_check"
    assert _verify(app, token, "gh-main", "hola", []).status_code == 422
    vid = _verify(app, token, "gh-main", "hola", ["two_fa"]).json()["verification_id"]
    other, _ = issue(app, ["gh-main"], scopes=VERIFY)
    r = _poll(app, other, vid)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "verification_not_found"
    assert _poll(app, token, "vf_doesnotexist00").status_code == 404


def test_a_check_that_does_not_apply_verifies_as_not_applicable_and_keeps_the_override(
    app, monkeypatch
) -> None:
    """Spec 018: the fresh snapshot (which, like every adapter's, carries no overrides) is
    stored with the operator's override kept, and the verdict is not_applicable — never a
    pass."""

    def mutate(repo: Repo) -> None:
        repo.applicability_overrides = {}  # adapters never return overrides
        repo.fails = [f for f in repo.fails if f != "security_md"]  # vacuous "pass"

    fake = _use(monkeypatch, FakeProvider(mutate))
    r = app.post(
        "/api/v1/applicability/overrides",
        json={
            "check_id": "security_md",
            "decision": "not_applicable",
            "reason": "Policy lives in the org .github repo",
            "repos": [{"connection_id": "gh-main", "repo_id": "get2know-web"}],
        },
    )
    assert r.status_code == 200, r.text
    token, _ = issue(app, ["gh-main"], scopes=VERIFY)
    r = _verify(app, token, "gh-main", "get2know-web", ["security_md"])
    assert r.status_code == 202, r.text
    v = _poll(app, token, r.json()["verification_id"]).json()
    assert fake.calls == 1 and v["status"] == "completed"
    (check,) = v["checks"]
    assert check["after"]["determination"] == "not_applicable"
    assert check["verdict"] == "not_applicable"
    assert v["outcome"] != "verified"
    assert "does not apply" in check["note"]
    assert _ui_det(app, "gh-main", "get2know-web", "security_md") == "not_applicable"
