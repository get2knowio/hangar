"""Spec 009: a remediation is verified only by the provider, never by a click or a write.

These drive the HTTP API against a LIVE connection whose provider is scripted per test (the
adapters' own HTTP behaviour is covered in ``test_remediation_branch_reuse``). Every case
checks the two things this spec separates: the merge or settings EVIDENCE the provider
reports, and the VERIFICATION a fresh read makes afterwards — and that only the second can
produce a pass.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import hangar.api.repos as repos_api
from hangar.domain.checks import all_checks
from hangar.domain.models import PrState, RemediationKind, RemediationState
from hangar.persistence.crypto import encrypt
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AuditRow, ConnectionRow, RemediationRow, RepoRow
from hangar.providers.base import (
    CorrectionPlan,
    CorrectionResult,
    PullRequestStatus,
    SettingChange,
)

LIVE = "live"
REPO = "api"
OLD = datetime(2026, 1, 1, tzinfo=UTC)
WRITE_CAPS = ["read_files", "read_settings", "write_settings", "open_pull_request", "deep_link"]


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class ScriptedProvider:
    """A live provider whose answers each test scripts. Records every call."""

    provider_type = "github"
    default_auth_mode = "pat"

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.content_version = 1
        self.pr: PullRequestStatus | None = None
        self.pr_error: Exception | None = None
        self.open_pr: tuple[int, str] | None = None
        self.next_pr = 101
        self.correct_error: Exception | None = None
        self.readback = {"dependabot_alerts": True, "dependabot_security_updates": True}
        self.partial = False
        self.read_error: Exception | None = None
        self.passes: set[str] = set()  # checks the NEXT fresh read reports passing
        self.revision = "f" * 40

    # -- seams the remediation service and reconcile use
    def deep_link(self, connection, repo, check_id) -> str:
        return f"https://github.com/acme/{repo.id}/settings"

    def pr_url(self, connection, repo, pr_number) -> str:
        return f"https://github.com/acme/{repo.id}/pull/{pr_number}"

    async def plan_correction(self, connection, request) -> CorrectionPlan:
        self.calls.append("plan")
        if request.kind is RemediationKind.settings_patch:
            return CorrectionPlan(
                check_id=request.check_id,
                kind=request.kind,
                settings=[
                    SettingChange("dependabot_alerts", "Dependabot alerts", False, True),
                    SettingChange(
                        "dependabot_security_updates", "Dependabot security updates", False, True
                    ),
                ],
                side_effects=["Security updates require Dependabot alerts."],
            )
        return CorrectionPlan(
            check_id=request.check_id,
            kind=request.kind,
            path="SECURITY.md",
            base_branch="main",
            base_revision="b" * 40,
            branch=f"hangar/{request.check_id}",
            title="t",
            body="b",
            content=f"# Security policy v{self.content_version}\n",
            diff="+x",
        )

    async def correct(self, connection, request) -> CorrectionResult:
        self.calls.append(f"correct:{request.kind.value}")
        if self.correct_error is not None:
            raise self.correct_error
        if request.kind is RemediationKind.settings_patch:
            return CorrectionResult(
                applied=True,
                summary="enabling Dependabot security updates failed (422)" if self.partial else "",
                readback=dict(self.readback),
                partial=self.partial,
            )
        if self.open_pr is not None:
            n, url = self.open_pr
            return CorrectionResult(
                applied=True, pr_url=url, pr_number=n, idempotent_hit=True, branch="hangar/x"
            )
        n = self.next_pr
        self.next_pr += 1
        self.open_pr = (n, f"https://github.com/acme/api/pull/{n}")
        return CorrectionResult(
            applied=True, pr_url=self.open_pr[1], pr_number=n, branch=f"hangar/{request.check_id}"
        )

    async def pull_request_status(self, connection, repo, pr_number) -> PullRequestStatus:
        self.calls.append("pr_status")
        if self.pr_error is not None:
            raise self.pr_error
        assert self.pr is not None, "the test did not script the PR"
        return self.pr

    async def interrogate(self, connection, repo_id, *, previous=None):
        self.calls.append("interrogate")
        if self.read_error is not None:
            raise self.read_error
        fresh = previous.model_copy(deep=True)
        fresh.last_evaluated_at = datetime.now(UTC)
        fresh.observed_revision = self.revision
        fresh.fails = [c for c in fresh.fails if c not in self.passes]
        return fresh

    # -- test helpers
    def merged(self, n: int = 101) -> None:
        self.open_pr = None
        self.pr = PullRequestStatus(
            number=n,
            state=PrState.merged,
            merged_at=datetime.now(UTC) - timedelta(minutes=1),
            merge_commit_sha="c" * 40,
            url=f"https://github.com/acme/api/pull/{n}",
        )


async def _seed_live(caps: list[str], *, is_demo: bool = False) -> None:
    async with get_sessionmaker()() as s:
        s.add(
            ConnectionRow(
                id=LIVE,
                label="gh:acme",
                provider_type="github",
                scope="org",
                auth_mode="pat",
                owner="acme",
                base_url="https://github.com",
                is_demo=is_demo,
                granted_capabilities=caps,
                credential_ciphertext=None if is_demo else encrypt("ghp_test"),
                created_at=datetime.now(UTC),
            )
        )
        s.add(
            RepoRow(
                id=REPO,
                connection_id=LIVE,
                description="",
                default_branch="main",
                fails=["security_md", "dependabot_security_updates", "license"],
                unknowns=[],
                evaluated=[c.id for c in all_checks()],
                last_evaluated_at=OLD,
                alerts={},
                pull_requests=[],
            )
        )
        await s.commit()


@pytest.fixture
def live(client: TestClient, monkeypatch) -> tuple[TestClient, ScriptedProvider]:
    _run(_seed_live(WRITE_CAPS))
    provider = ScriptedProvider()
    monkeypatch.setattr(repos_api, "provider_for", lambda connection: provider)
    return client, provider


def _url(check: str, action: str, conn: str = LIVE, repo: str = REPO) -> str:
    return f"/api/v1/repos/{conn}/{repo}/checks/{check}/{action}"


def _check(client: TestClient, check: str, conn: str = LIVE, repo: str = REPO) -> dict:
    detail = client.get(f"/api/v1/repos/{conn}/{repo}").json()
    for group in detail["check_groups"]:
        for c in group["checks"]:
            if c["id"] == check:
                return c
    raise AssertionError(check)


async def _audit_rows(check_id: str) -> list[AuditRow]:
    async with get_sessionmaker()() as s:
        rows = await s.execute(
            select(AuditRow).where(AuditRow.check_id == check_id).order_by(AuditRow.id)
        )
        return list(rows.scalars())


def _outcomes(check_id: str) -> list[str | None]:
    return [r.outcome for r in _run(_audit_rows(check_id))]


def _open(client: TestClient, check: str = "security_md") -> dict:
    r = client.post(_url(check, "remediate"), json={"kind": "config_pr"})
    assert r.status_code == 200, r.text
    return r.json()


# --------------------------------------------------------------------------- config PRs
def test_an_open_pr_is_pending_and_reconcile_records_it_still_open(live) -> None:
    client, provider = live
    body = _open(client)
    assert body["state"] == "pr_open" and body["outcome"] == "pr_opened"
    assert body["simulated"] is False
    assert body["audit"]["outcome"] == "pr_opened" and body["audit"]["check_id"] == "security_md"
    assert _check(client, "security_md")["determination"] == "pending"

    provider.pr = PullRequestStatus(101, PrState.open, None, None, None)
    r = client.post(_url("security_md", "reconcile")).json()
    assert r["state"] == "pr_open" and r["remediation"]["merge"]["state"] == "open"
    assert r["audit"]["outcome"] == "pr_open"
    assert r["determination"] == "fail"  # the snapshot, not the overlay
    assert "interrogate" not in provider.calls  # nothing to verify while the PR is open


def test_a_pr_closed_without_merging_is_recorded_and_the_finding_fails(live) -> None:
    client, provider = live
    _open(client)
    provider.open_pr = None
    provider.pr = PullRequestStatus(101, PrState.closed, None, None, None)
    r = client.post(_url("security_md", "reconcile")).json()
    assert r["state"] == "pr_closed" and r["remediation"]["merge"]["state"] == "closed"
    assert r["audit"]["outcome"] == "pr_closed"
    c = _check(client, "security_md")
    assert c["determination"] == "fail" and c["status"] == "fail"
    # A new attempt opens a new PR (the live provider is asked; nothing stale is surfaced).
    body = _open(client)
    assert body["idempotent_hit"] is False and body["pr_url"].endswith("/pull/102")
    assert body["remediation"]["merge"] is None  # earlier evidence does not carry over


def test_a_merged_pr_that_still_fails_is_merged_not_verified(live) -> None:
    client, provider = live
    _open(client)
    provider.merged()
    r = client.post(_url("security_md", "reconcile")).json()
    rec = r["remediation"]
    assert r["state"] == "merged"
    assert rec["merge"]["state"] == "merged" and rec["merge"]["merge_commit_sha"] == "c" * 40
    assert rec["verification"]["status"] == "still_failing"
    assert rec["verification"]["revision"] == "f" * 40
    assert r["determination"] == "fail"
    assert [a["outcome"] for a in r["audits"]] == ["pr_merged", "not_verified"]
    assert provider.calls.count("interrogate") == 1
    c = _check(client, "security_md")
    assert c["determination"] == "fail" and c["remediation"]["state"] == "merged"


def test_a_merged_pr_that_passes_a_fresh_read_is_verified(live) -> None:
    client, provider = live
    _open(client)
    provider.merged()
    provider.passes = {"security_md"}
    r = client.post(_url("security_md", "reconcile")).json()
    assert r["state"] == "verified" and r["determination"] == "verified_pass"
    assert r["remediation"]["verification"]["status"] == "verified_pass"
    assert [a["outcome"] for a in r["audits"]] == ["pr_merged", "verified"]
    assert _check(client, "security_md")["determination"] == "verified_pass"
    # A second check re-verifies from the snapshot read after the merge: no new provider read,
    # and the merge is not audited twice.
    reads = provider.calls.count("interrogate")
    r2 = client.post(_url("security_md", "reconcile")).json()
    assert r2["state"] == "verified" and provider.calls.count("interrogate") == reads
    assert [a["outcome"] for a in r2["audits"]] == ["verified"]


def test_later_drift_shows_on_the_record_and_never_keeps_a_pass(live) -> None:
    client, provider = live
    _open(client)
    provider.merged()
    provider.passes = {"security_md"}
    client.post(_url("security_md", "reconcile"))

    async def regress() -> None:  # a later sync sees the file removed
        async with get_sessionmaker()() as s:
            row = await s.get(RepoRow, (REPO, LIVE))
            row.fails = [*row.fails, "security_md"]
            row.last_evaluated_at = datetime.now(UTC)
            await s.commit()

    _run(regress())
    c = _check(client, "security_md")
    assert c["determination"] == "fail" and c["remediation"]["drifted"] is True
    provider.passes = set()
    r = client.post(_url("security_md", "reconcile")).json()
    assert r["state"] == "merged" and r["remediation"]["drifted"] is False
    assert r["remediation"]["verification"]["status"] == "still_failing"


def test_provider_down_changes_nothing_but_the_error(live) -> None:
    client, provider = live
    _open(client)
    provider.pr_error = ConnectionError("github down")
    before = _check(client, "security_md")
    r = client.post(_url("security_md", "reconcile"))
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "pr_open"
    assert body["remediation"]["reconcile_error"] == "provider_unavailable"
    assert body["remediation"]["merge"] is None
    assert body["audit"]["outcome"] == "provider_unavailable"
    assert _check(client, "security_md")["determination"] == before["determination"] == "pending"


def test_verification_unavailable_after_a_merge_is_not_a_pass(live) -> None:
    client, provider = live
    _open(client)
    provider.merged()
    provider.read_error = TimeoutError()
    r = client.post(_url("security_md", "reconcile")).json()
    assert r["state"] == "merged"
    assert r["remediation"]["verification"]["status"] == "unavailable"
    assert [a["outcome"] for a in r["audits"]] == ["pr_merged", "verification_unavailable"]
    assert r["determination"] == "fail"


def test_the_legacy_merge_endpoint_is_reconcile_and_never_a_click_pass(live) -> None:
    client, provider = live
    _open(client)
    provider.open_pr = None
    provider.pr = PullRequestStatus(101, PrState.open, None, None, None)
    r = client.post(_url("security_md", "merge"))
    assert r.status_code == 200
    assert r.json()["state"] == "pr_open" and "pr_status" in provider.calls
    assert _check(client, "security_md")["determination"] == "pending"
    # Nothing recorded to reconcile -> 409, and no audit row is fabricated.
    assert client.post(_url("license", "merge")).status_code == 409
    assert _outcomes("license") == []


def test_idempotent_retry_surfaces_the_pr_and_writes_no_audit(live) -> None:
    client, provider = live
    first = _open(client)
    again = _open(client)
    assert again["idempotent_hit"] is True and again["pr_url"] == first["pr_url"]
    assert again["audit"] is None and again["audits"] == []
    assert _outcomes("security_md") == ["pr_opened"]
    assert provider.calls.count("correct:config_pr") == 2  # the provider was asked both times


def test_a_failed_correction_is_audited_and_reported(live) -> None:
    client, provider = live
    provider.correct_error = RuntimeError("422 Reference already exists")
    r = client.post(_url("security_md", "remediate"), json={"kind": "config_pr"})
    assert r.status_code == 502
    detail = r.json()["detail"]
    assert detail["code"] == "correction_failed"
    assert detail["audit"]["outcome"] == "failed" and detail["audit"]["actor"]
    assert _outcomes("security_md") == ["failed"]
    assert _check(client, "security_md")["determination"] == "fail"


# ------------------------------------------------------------------- preview / consent
def test_the_preview_writes_nothing_and_its_digest_binds_consent(live) -> None:
    client, provider = live
    plan = client.get(_url("security_md", "remediation-preview")).json()
    assert plan["path"] == "SECURITY.md" and plan["simulated"] is False and plan["plan_digest"]
    assert [c for c in provider.calls if c.startswith("correct")] == []
    assert _outcomes("security_md") == []

    provider.content_version = 2  # the change differs from the consented preview
    r = client.post(
        _url("security_md", "remediate"),
        json={"kind": "config_pr", "plan_digest": plan["plan_digest"]},
    )
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "plan_changed" and detail["plan"]["plan_digest"] != plan["plan_digest"]
    assert [c for c in provider.calls if c.startswith("correct")] == []
    assert _outcomes("security_md") == []

    ok = client.post(
        _url("security_md", "remediate"),
        json={"kind": "config_pr", "plan_digest": detail["plan"]["plan_digest"]},
    )
    assert ok.status_code == 200 and ok.json()["outcome"] == "pr_opened"


def test_the_settings_preview_discloses_both_settings_and_alerts(live) -> None:
    client, _ = live
    plan = client.get(_url("dependabot_security_updates", "remediation-preview")).json()
    assert [s["name"] for s in plan["settings"]] == [
        "dependabot_alerts",
        "dependabot_security_updates",
    ]
    assert any("alerts" in e for e in plan["side_effects"])


# ---------------------------------------------------------------------------- settings
def test_settings_write_is_applied_then_verified_only_by_a_fresh_read(live) -> None:
    client, provider = live
    provider.passes = {"dependabot_security_updates"}
    r = client.post(
        _url("dependabot_security_updates", "remediate"), json={"kind": "settings_patch"}
    )
    body = r.json()
    assert body["readback"] == {"dependabot_alerts": True, "dependabot_security_updates": True}
    assert [a["outcome"] for a in body["audits"]] == ["settings_applied", "verified"]
    assert body["state"] == "verified" and body["remediation"]["applied_at"]
    assert _check(client, "dependabot_security_updates")["determination"] == "verified_pass"


def test_a_settings_write_the_read_does_not_confirm_is_applied_not_passing(live) -> None:
    client, provider = live
    r = client.post(
        _url("dependabot_security_updates", "remediate"), json={"kind": "settings_patch"}
    )
    body = r.json()
    assert body["state"] == "applied"
    assert body["remediation"]["verification"]["status"] == "still_failing"
    assert [a["outcome"] for a in body["audits"]] == ["settings_applied", "not_verified"]
    assert _check(client, "dependabot_security_updates")["determination"] == "fail"


def test_partial_settings_completion_is_audited_as_partial(live) -> None:
    client, provider = live
    provider.partial = True
    provider.readback = {"dependabot_alerts": True, "dependabot_security_updates": False}
    body = client.post(
        _url("dependabot_security_updates", "remediate"), json={"kind": "settings_patch"}
    ).json()
    assert body["partial"] is True and body["outcome"] == "partial"
    assert body["readback"]["dependabot_security_updates"] is False
    assert body["audits"][0]["outcome"] == "partial"
    assert "Dependabot security updates off" in body["audits"][0]["result"]
    assert body["state"] == "applied"
    assert _check(client, "dependabot_security_updates")["determination"] == "fail"


# ------------------------------------------------------------- no pass from local state
def test_no_local_record_state_on_a_live_connection_produces_a_pass(live) -> None:
    """Write every evidence state straight into the table: the finding stays the snapshot's."""
    client, _ = live

    async def write(state: str) -> None:
        async with get_sessionmaker()() as s:
            row = await s.get(RemediationRow, (LIVE, REPO, "license"))
            if row is None:
                row = RemediationRow(connection_id=LIVE, repo_id=REPO, check_id="license")
                s.add(row)
            row.kind, row.state, row.pr_number = "config_pr", state, 5
            row.pr_state, row.verification = "merged", "verified_pass"
            await s.commit()

    for state in ("fixed", "merged", "applied", "verified", "pr_closed", "deep_link"):
        _run(write(state))
        c = _check(client, "license")
        assert c["determination"] == "fail", state
        assert c["status"] == "fail", state
    overview = client.get("/api/v1/fleet/overview").json()
    assert overview["summary"]["repo_count"] >= 1


# ------------------------------------------------------------------- read-only access
def test_read_only_connection_keeps_report_and_deep_link_usable(client, monkeypatch) -> None:
    _run(_seed_live(["read_files", "read_settings", "deep_link"]))
    provider = ScriptedProvider()
    monkeypatch.setattr(repos_api, "provider_for", lambda connection: provider)
    r = client.post(_url("security_md", "remediate"), json={"kind": "config_pr"})
    assert r.status_code == 403 and r.json()["deep_link_url"].startswith("https://github.com/")
    report = client.post(_url("security_md", "remediate"), json={"kind": "report"})
    assert report.status_code == 200
    assert report.json()["state"] is None and report.json()["outcome"] == "reported"
    link = client.post(_url("branch_protection", "remediate"), json={"kind": "deep_link"})
    assert link.status_code == 200 and link.json()["outcome"] == "deep_link"
    assert [c for c in provider.calls if c.startswith("correct:config")] == []
    assert _outcomes("security_md") == ["deep_link", "reported"]


# ------------------------------------------------------------------------- demo / isolation
def test_demo_merge_is_simulated_and_labelled(client) -> None:
    """The seeded demo connection keeps the prototype flow, every step labelled simulated."""
    r = client.post(_url("license", "remediate", "gh-main", "hangar"), json={"kind": "config_pr"})
    body = r.json()
    assert body["simulated"] is True
    m = client.post(_url("license", "reconcile", "gh-main", "hangar")).json()
    assert m["state"] == "fixed" and m["remediation"]["simulated"] is True
    assert "simulated" in m["audit"]["result"] and m["audit"]["outcome"] == "simulated"
    c = _check(client, "license", "gh-main", "hangar")
    assert c["determination"] == "remediated"
    assert "Simulated" in c["evidence"]


def test_same_named_repos_on_two_connections_do_not_share_a_remediation(live) -> None:
    client, provider = live

    async def twin() -> None:
        async with get_sessionmaker()() as s:
            row = await s.get(RepoRow, (REPO, LIVE))
            s.add(
                ConnectionRow(
                    id="live2",
                    label="gh:other",
                    provider_type="github",
                    scope="org",
                    auth_mode="pat",
                    owner="other",
                    base_url="https://github.com",
                    is_demo=False,
                    granted_capabilities=WRITE_CAPS,
                    credential_ciphertext=encrypt("ghp_other"),
                    created_at=datetime.now(UTC),
                )
            )
            s.add(
                RepoRow(
                    id=REPO,
                    connection_id="live2",
                    description="",
                    default_branch="main",
                    fails=list(row.fails),
                    unknowns=[],
                    evaluated=list(row.evaluated),
                    last_evaluated_at=OLD,
                    alerts={},
                    pull_requests=[],
                )
            )
            await s.commit()

    _run(twin())
    _open(client)
    assert _check(client, "security_md")["determination"] == "pending"
    other = _check(client, "security_md", "live2")
    assert other["determination"] == "fail" and other.get("remediation") is None
    assert client.post(_url("security_md", "reconcile", "live2")).status_code == 409


def test_remediation_states_round_trip_through_the_record(live) -> None:
    client, provider = live
    _open(client)
    rec = _check(client, "security_md")["remediation"]
    assert rec["state"] == RemediationState.pr_open.value and rec["can_reconcile"] is True
    assert rec["simulated"] is False and rec["branch"] == "hangar/security_md"


def test_a_converted_settings_row_without_a_time_is_verified_by_a_fresh_read(live) -> None:
    """Regression: a pre-spec-009 live ``fixed`` settings row becomes ``applied`` with no
    ``applied_at``; "Check with provider" must still verify it, with a fresh read."""
    client, provider = live

    async def legacy() -> None:
        async with get_sessionmaker()() as s:
            s.add(
                RemediationRow(
                    connection_id=LIVE,
                    repo_id=REPO,
                    check_id="dependabot_security_updates",
                    kind="settings_patch",
                    state="applied",
                )
            )
            await s.commit()

    _run(legacy())
    provider.passes = {"dependabot_security_updates"}
    r = client.post(_url("dependabot_security_updates", "reconcile"))
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "verified" and provider.calls.count("interrogate") == 1


def test_a_merged_fix_for_a_check_that_stopped_applying_verifies_as_not_applicable(
    live,
) -> None:
    """Spec 018: an operator marks the check not applicable while its PR is open. The fresh
    read after the merge (whose snapshot, like every adapter's, carries no overrides) is
    stored with the override kept, and the verification records not_applicable — never a
    verified pass."""
    client, provider = live
    _open(client)
    r = client.post(
        "/api/v1/applicability/overrides",
        json={
            "check_id": "security_md",
            "decision": "not_applicable",
            "reason": "Policy lives in the org .github repo",
            "repos": [{"connection_id": LIVE, "repo_id": REPO}],
        },
    )
    assert r.status_code == 200, r.text
    provider.merged()
    provider.passes = {"security_md"}
    original = provider.interrogate

    async def without_overrides(connection, repo_id, *, previous=None):  # noqa: ANN001, ANN202
        fresh = await original(connection, repo_id, previous=previous)
        fresh.applicability_overrides = {}
        return fresh

    provider.interrogate = without_overrides  # type: ignore[method-assign]
    r = client.post(_url("security_md", "reconcile")).json()
    assert r["determination"] == "not_applicable"
    assert r["remediation"]["verification"]["status"] == "not_applicable"
    assert r["state"] != "verified"
    c = _check(client, "security_md")
    assert c["determination"] == "not_applicable"
    assert c["applicability"]["source"] == "operator"
