"""Issue #222 — the agent surface reports the revision a snapshot was evaluated at, and
``hangar_verify_fix`` compares ``expected_revision`` with the commit the fresh read evaluated.

``confirmed`` lets the checks decide; ``mismatch`` is ``inconclusive`` (never a pass, even when
every check passes); an undeterminable revision keeps an all-pass ``inconclusive``. Demo
connections keep reporting ``null`` with their reason.
"""

from __future__ import annotations

import pytest

from hangar.agent_contract import RevisionStatus
from hangar.domain.checks import all_checks
from hangar.services.verification import revision_status
from tests.integration.agent_support import agent_app, bearer, issue, run
from tests.integration.sync_fakes import add_live_connection, put_repo
from tests.integration.test_agent_verify import FakeProvider, _poll, _use, _verify

VERIFY = ["findings:read", "verify"]
HEAD = "0123456789abcdef0123456789abcdef01234567"
OTHER = "fedcba9876543210fedcba9876543210fedcba98"


@pytest.fixture
def app(monkeypatch):
    with agent_app(monkeypatch) as c:
        yield c


def _live(revision: str | None = HEAD, **fields) -> str:
    async def add() -> str:
        cid = await add_live_connection()
        await put_repo(
            cid,
            "api",
            fails=["security_md"],
            evaluated=[c.id for c in all_checks()],
            observed_revision=revision,
            **fields,
        )
        return cid

    return run(add())


def _findings(c, token, cid, rid="api"):
    return c.get(f"/api/v1/agent/repos/{cid}/{rid}/findings", headers=bearer(token)).json()


def test_findings_and_fix_plans_name_the_evaluated_revision(app) -> None:
    cid = _live()
    token, _ = issue(app, [cid])
    body = _findings(app, token, cid)
    assert body["observed_revision"] == HEAD
    assert body["observed_revision_unavailable_reason"] is None
    assert body["simulated"] is False
    plan = app.get(
        f"/api/v1/agent/repos/{cid}/api/checks/security_md/plan",
        params={"evaluation_id": body["evaluation_id"]},
        headers=bearer(token),
    ).json()
    assert plan["observed"]["observed_revision"] == HEAD
    assert plan["observed"]["observed_revision_unavailable_reason"] is None


def test_an_unknown_revision_says_why(app) -> None:
    cid = _live(revision=None)
    token, _ = issue(app, [cid])
    body = _findings(app, token, cid)
    assert body["observed_revision"] is None
    assert body["observed_revision_unavailable_reason"].startswith("revision_not_observed")


def test_a_webhook_superseded_revision_says_so(app) -> None:
    cid = _live(revision=None, event_state={"revision_superseded": True})
    token, _ = issue(app, [cid])
    body = _findings(app, token, cid)
    assert body["observed_revision"] is None
    assert body["observed_revision_unavailable_reason"].startswith("revision_superseded")


def test_demo_connections_still_report_no_revision(app) -> None:
    token, _ = issue(app, ["gh-main"])
    body = _findings(app, token, "gh-main", "get2know-web")
    assert body["observed_revision"] is None
    assert body["observed_revision_unavailable_reason"].startswith(
        "provider_does_not_report_revision"
    )


def _fixed_at(revision: str | None, *, fix: bool = True):
    def mutate(repo) -> None:
        if fix:
            repo.fails = [f for f in repo.fails if f != "security_md"]
        repo.observed_revision = revision

    return mutate


def _run_verify(app, monkeypatch, read_revision, expected, *, fix: bool = True) -> dict:
    cid = _live(revision="9" * 40)  # the cached snapshot's (older) revision is never reused
    _use(monkeypatch, FakeProvider(_fixed_at(read_revision, fix=fix)))
    token, _ = issue(app, [cid], scopes=VERIFY)
    extra = {"expected_revision": expected} if expected is not None else {}
    r = _verify(app, token, cid, "api", ["security_md"], **extra)
    assert r.status_code == 202, r.text
    return _poll(app, token, r.json()["verification_id"]).json()


def test_a_confirmed_revision_lets_a_passing_read_verify(app, monkeypatch) -> None:
    v = _run_verify(app, monkeypatch, HEAD, HEAD)
    assert (v["outcome"], v["error_code"]) == ("verified", None)
    assert v["revision"] == {
        "expected": HEAD,
        "observed": HEAD,
        "status": "confirmed",
        "reason": None,
    }


def test_an_abbreviated_sha_confirms_its_commit(app, monkeypatch) -> None:
    v = _run_verify(app, monkeypatch, HEAD, HEAD[:7].upper())
    assert v["revision"]["status"] == "confirmed" and v["outcome"] == "verified"


def test_a_mismatch_is_never_a_pass(app, monkeypatch) -> None:
    v = _run_verify(app, monkeypatch, OTHER, HEAD)
    assert v["checks"][0]["verdict"] == "verified_pass"  # the check itself passed …
    assert (v["outcome"], v["error_code"]) == ("inconclusive", "revision_mismatch")  # … but
    assert v["revision"]["status"] == "mismatch" and v["revision"]["observed"] == OTHER
    assert v["revision"]["reason"]
    assert "different commit" in v["guidance"]


def test_a_mismatch_with_a_failing_check_is_still_inconclusive(app, monkeypatch) -> None:
    """A read of another commit says nothing about the agent's commit either way."""
    v = _run_verify(app, monkeypatch, OTHER, HEAD, fix=False)
    assert v["checks"][0]["verdict"] == "still_failing"
    assert (v["outcome"], v["error_code"]) == ("inconclusive", "revision_mismatch")


def test_a_read_without_a_revision_cannot_confirm_one(app, monkeypatch) -> None:
    v = _run_verify(app, monkeypatch, None, HEAD)
    assert (v["outcome"], v["error_code"]) == ("inconclusive", "revision_unconfirmed")
    assert v["revision"]["observed"] is None and v["revision"]["status"] == "unconfirmed"
    assert "could not determine" in v["revision"]["reason"]


def test_without_an_expected_revision_the_observed_one_is_still_reported(app, monkeypatch):
    v = _run_verify(app, monkeypatch, HEAD, None)
    assert v["outcome"] == "verified"
    assert v["revision"] == {
        "expected": None,
        "observed": HEAD,
        "status": "not_requested",
        "reason": None,
    }


@pytest.mark.parametrize(
    ("expected", "observed", "status"),
    [
        (None, HEAD, RevisionStatus.not_requested),
        (HEAD, HEAD, RevisionStatus.confirmed),
        (HEAD[:7], HEAD, RevisionStatus.confirmed),
        (HEAD[:6], HEAD, RevisionStatus.unconfirmed),  # too short to name a commit
        ("main", HEAD, RevisionStatus.unconfirmed),  # a branch name is not a commit
        (OTHER, HEAD, RevisionStatus.mismatch),
        (HEAD, None, RevisionStatus.unconfirmed),
    ],
)
def test_revision_status(expected, observed, status) -> None:
    assert revision_status(expected, observed) is status
