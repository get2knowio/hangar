"""Spec 011 US3/US5: bounds, quota, cancellation, restart, retry, revalidation, redaction.

Driven at the service level against a scripted live provider (patched in at the provider seam)
so each case controls timing exactly: hold a target mid-write, kill the executor mid-flight,
answer with a rate limit, report a quota. Every write still goes through spec 009's
``RemediationService``; the provider's own HTTP behaviour is covered by
``test_bulk_mixed_batch`` against the real GitHub adapter.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from hangar.config import get_settings
from hangar.domain.checks import all_checks
from hangar.domain.models import RemediationKind
from hangar.persistence import bulk_store
from hangar.persistence import repositories as repo_store
from hangar.persistence.crypto import encrypt
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import AuditRow, BulkRunRow, BulkTargetRow, ConnectionRow, RepoRow
from hangar.providers.base import (
    CorrectionPlan,
    CorrectionResult,
    ProviderRateLimited,
    QuotaState,
)
from hangar.services import fleet_remediation as bulk
from hangar.services.fleet_remediation import BulkError


@pytest.fixture(autouse=True)
def _bulk_writes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bulk writes are off by default for the beta; these tests exercise them, so opt in."""
    monkeypatch.setattr(get_settings(), "bulk_writes", True)


CHECK = "security_md"
WRITE_CAPS = ["read_files", "read_settings", "write_settings", "open_pull_request", "deep_link"]
EVALUATED = [c.id for c in all_checks()]
TOKEN = "ghp_execution_SECRET_abcdef0123456789"


class ScriptedProvider:
    """A live provider whose timing and answers each test scripts."""

    provider_type = "github"
    default_auth_mode = "pat"

    def __init__(self) -> None:
        self.content: dict[tuple[str, str], int] = {}
        self.prs: dict[tuple[str, str], int] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.hold: set[tuple[str, str]] = set()
        self.hang_after_accept: set[tuple[str, str]] = set()
        self.fail: dict[tuple[str, str], Exception] = {}
        self.quotas: dict[str, QuotaState] = {}
        self.in_flight: Counter[str] = Counter()
        self.max_per_connection: Counter[str] = Counter()
        self.max_global = 0
        self.next_pr = 1

    def deep_link(self, connection, repo, check_id) -> str:
        return f"https://provider.test/{connection.id}/{repo.id}/settings"

    def pr_url(self, connection, repo, pr_number) -> str:
        return f"https://provider.test/{connection.id}/{repo.id}/pull/{pr_number}"

    def quota(self, connection):
        return self.quotas.get(connection.id)

    async def plan_correction(self, connection, request) -> CorrectionPlan:
        key = (connection.id, request.repo.id)
        self.calls.append(("plan", *key))
        pr = self.prs.get(key)
        return CorrectionPlan(
            check_id=request.check_id, kind=request.kind, path="SECURITY.md",
            base_branch="main", base_revision="b" * 40, branch=f"hangar/{request.check_id}",
            title="t", body="b", content=f"# Security v{self.content.get(key, 1)}\n", diff="+",
            existing_pr_number=pr, existing_pr_url=self.pr_url(connection, request.repo, pr)
            if pr else None,
        )  # fmt: skip

    async def correct(self, connection, request) -> CorrectionResult:
        key = (connection.id, request.repo.id)
        self.calls.append(("correct", *key))
        self.in_flight[connection.id] += 1
        self.max_per_connection[connection.id] = max(
            self.max_per_connection[connection.id], self.in_flight[connection.id]
        )
        self.max_global = max(self.max_global, sum(self.in_flight.values()))
        try:
            while key in self.hold:  # noqa: ASYNC110 - tests release a hold by mutating the set
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.02)  # give other connections the chance to overlap
            if key in self.fail:
                raise self.fail[key]
            if key in self.prs:
                n = self.prs[key]
                return CorrectionResult(
                    applied=True, pr_number=n, pr_url=self.pr_url(connection, request.repo, n),
                    idempotent_hit=True, branch="hangar/security_md",
                )  # fmt: skip
            n = self.next_pr
            self.next_pr += 1
            self.prs[key] = n
            if key in self.hang_after_accept:
                await asyncio.sleep(3600)  # accepted; the process dies before recording it
            return CorrectionResult(
                applied=True, pr_number=n, pr_url=self.pr_url(connection, request.repo, n),
                branch="hangar/security_md",
            )  # fmt: skip
        finally:
            self.in_flight[connection.id] -= 1

    def corrected(self, key: tuple[str, str]) -> int:
        return sum(1 for c in self.calls if c == ("correct", *key))


@pytest.fixture
async def provider(session, monkeypatch) -> ScriptedProvider:
    stub = ScriptedProvider()
    monkeypatch.setattr(bulk, "provider_for", lambda connection: stub)
    now = datetime.now(UTC)
    for conn in ("c1", "c2", "c3"):
        session.add(
            ConnectionRow(
                id=conn, label=f"gh:{conn}", provider_type="github", scope="org",
                auth_mode="pat", owner=conn, base_url="https://github.com", is_demo=False,
                granted_capabilities=WRITE_CAPS, credential_ciphertext=encrypt(TOKEN),
                created_at=now,
            )
        )  # fmt: skip
    await session.flush()
    for conn in ("c1", "c2", "c3"):
        for repo in ("r1", "r2", "r3"):
            session.add(
                RepoRow(
                    id=repo, connection_id=conn, description="", default_branch="main",
                    fails=[CHECK], unknowns=[], evaluated=EVALUATED, last_evaluated_at=now,
                    alerts={}, pull_requests=[],
                )
            )  # fmt: skip
    await session.commit()
    yield stub
    await bulk.shutdown()


async def _plan(session, conns=("c1", "c2", "c3")) -> str:
    return await bulk.create_plan(
        session, check_id=CHECK, connection_ids=list(conns), targets=None, actor="planner"
    )


async def _finish(run_id: str) -> None:
    task = bulk._ACTIVE.get(run_id)
    if task is not None:
        await asyncio.wait_for(asyncio.shield(task), 20)


async def _targets(run_id: str) -> dict[tuple[str, str], BulkTargetRow]:
    async with get_sessionmaker()() as s:
        return {(t.connection_id, t.repo_id): t for t in await bulk_store.list_targets(s, run_id)}


async def _status(run_id: str) -> str:
    async with get_sessionmaker()() as s:
        return (await bulk.load(s, run_id)).status


async def _until(predicate, within: float = 10) -> None:
    deadline = asyncio.get_running_loop().time() + within
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.005)


# --------------------------------------------------------------------------- bounds (US5)
async def test_one_target_per_connection_and_a_bounded_number_of_connections(
    session, provider, monkeypatch
) -> None:
    monkeypatch.setattr(get_settings(), "bulk_concurrency", 2)
    run_id = await _plan(session)
    await bulk.confirm(session, run_id, "operator")
    await _finish(run_id)

    assert max(provider.max_per_connection.values()) == 1
    assert provider.max_global == 2  # parallel across connections, never beyond the bound
    targets = await _targets(run_id)
    assert {t.state for t in targets.values()} == {"succeeded"}
    assert await _status(run_id) == "completed"


async def test_a_connection_at_its_quota_floor_is_deferred_not_attempted(
    session, provider, monkeypatch
) -> None:
    run_id = await _plan(session, ("c1", "c2"))
    # 5,000/h at share 0.8: the poller keeps 1,000 in reserve; bulk stops at 500.
    reset = datetime.now(UTC) + timedelta(minutes=30)
    provider.quotas["c1"] = QuotaState(limit=5000, remaining=500, reset_at=reset)
    provider.quotas["c2"] = QuotaState(limit=5000, remaining=501, reset_at=reset)
    await bulk.confirm(session, run_id, "operator")
    await _finish(run_id)

    targets = await _targets(run_id)
    assert all(provider.corrected(("c1", r)) == 0 for r in ("r1", "r2", "r3"))
    assert {(t.state, t.outcome) for k, t in targets.items() if k[0] == "c1"} == {
        ("failed", "quota_reserve")
    }
    assert {t.state for k, t in targets.items() if k[0] == "c2"} == {"succeeded"}

    # The quota window reset: retry runs exactly the deferred targets.
    provider.quotas.clear()
    await bulk.retry(session, run_id, "operator")
    await _finish(run_id)
    assert all(provider.corrected(("c1", r)) == 1 for r in ("r1", "r2", "r3"))
    assert all(provider.corrected(("c2", r)) == 1 for r in ("r1", "r2", "r3"))


async def test_planning_excludes_targets_at_the_quota_floor(session, provider) -> None:
    provider.quotas["c1"] = QuotaState(limit=5000, remaining=10, reset_at=None)
    run_id = await _plan(session, ("c1",))
    targets = await _targets(run_id)
    assert {t.exclusion_reason for t in targets.values()} == {"quota_reserve"}
    assert provider.calls == []  # not even a preview read


async def test_a_rate_limit_defers_the_rest_of_that_connection(
    session, provider, monkeypatch
) -> None:
    monkeypatch.setattr(get_settings(), "bulk_concurrency", 1)
    run_id = await _plan(session, ("c1", "c2"))
    provider.fail[("c1", "r1")] = ProviderRateLimited("rate limit", retry_after_seconds=60)
    await bulk.confirm(session, run_id, "operator")
    await _finish(run_id)

    targets = await _targets(run_id)
    assert (targets[("c1", "r1")].state, targets[("c1", "r1")].outcome) == (
        "failed",
        "rate_limited",
    )
    for r in ("r2", "r3"):
        assert targets[("c1", r)].outcome == "rate_limited"
        assert provider.corrected(("c1", r)) == 0  # deferred, never attempted
    assert {targets[("c2", r)].state for r in ("r1", "r2", "r3")} == {"succeeded"}


# ------------------------------------------------------------------- cancel / restart (US3)
async def test_cancel_lets_the_in_flight_target_finish_and_starts_nothing_new(
    session, provider, monkeypatch
) -> None:
    monkeypatch.setattr(get_settings(), "bulk_concurrency", 1)
    run_id = await _plan(session, ("c1",))
    provider.hold.add(("c1", "r1"))
    await bulk.confirm(session, run_id, "operator")
    await _until(lambda: provider.in_flight["c1"] == 1)

    await bulk.cancel(session, run_id, "operator")
    assert await _status(run_id) == "cancelling"
    provider.hold.clear()
    await _finish(run_id)

    targets = await _targets(run_id)
    assert (targets[("c1", "r1")].state, targets[("c1", "r1")].outcome) == (
        "succeeded",
        "pr_opened",
    )
    assert {targets[("c1", r)].state for r in ("r2", "r3")} == {"cancelled"}
    assert provider.corrected(("c1", "r2")) == provider.corrected(("c1", "r3")) == 0
    assert await _status(run_id) == "cancelled"


async def test_a_planned_run_can_be_cancelled_and_never_executes(session, provider) -> None:
    run_id = await _plan(session, ("c1",))
    await bulk.cancel(session, run_id, "operator")
    assert await _status(run_id) == "cancelled"
    with pytest.raises(BulkError) as err:
        await bulk.confirm(session, run_id, "operator")
    assert err.value.code == "invalid_state"
    assert [c for c in provider.calls if c[0] == "correct"] == []


async def test_a_crash_after_acceptance_resumes_without_a_second_pr(
    session, provider, monkeypatch
) -> None:
    monkeypatch.setattr(get_settings(), "bulk_concurrency", 1)
    run_id = await _plan(session, ("c1",))
    provider.hang_after_accept.add(("c1", "r2"))
    await bulk.confirm(session, run_id, "operator")
    await _until(lambda: ("c1", "r2") in provider.prs)

    # The process dies: its executor vanishes mid-call, after the provider accepted the PR.
    task = bulk._ACTIVE[run_id]
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert run_id not in bulk._ACTIVE

    assert await _status(run_id) == "interrupted"  # detected on read, never auto-resumed
    targets = await _targets(run_id)
    assert (targets[("c1", "r2")].state, targets[("c1", "r2")].outcome) == (
        "pending",
        "interrupted",
    )
    assert targets[("c1", "r1")].state == "succeeded"
    assert targets[("c1", "r3")].state == "pending"

    provider.hang_after_accept.clear()
    await bulk.resume(session, run_id, "resumer")
    await _finish(run_id)
    targets = await _targets(run_id)
    r2 = targets[("c1", "r2")]
    assert (r2.state, r2.outcome, r2.attempts, r2.actor) == (
        "succeeded",
        "pr_already_open",
        2,
        "resumer",
    )
    assert r2.pr_url == "https://provider.test/c1/r2/pull/2"
    assert list(provider.prs.values()).count(2) == 1 and provider.next_pr == 4  # no extra PR
    assert targets[("c1", "r1")].attempts == 1  # finished targets are not re-run
    # The trail names the PR the interrupted attempt created.
    audit = (await session.execute(select(AuditRow).where(AuditRow.id == r2.audit_id))).scalar_one()
    assert audit.outcome == "pr_open" and audit.actor == "resumer"
    assert audit.pr_url == r2.pr_url


async def test_shutdown_records_the_run_interrupted(session, provider) -> None:
    run_id = await _plan(session, ("c1",))
    provider.hold.add(("c1", "r1"))
    await bulk.confirm(session, run_id, "operator")
    await _until(lambda: provider.in_flight["c1"] == 1)
    await bulk.shutdown()
    assert await _status(run_id) == "interrupted"
    targets = await _targets(run_id)
    assert targets[("c1", "r1")].state == "pending"


async def test_a_dead_processes_lease_is_detected_once_it_expires(session, provider) -> None:
    run_id = await _plan(session, ("c1",))
    async with get_sessionmaker()() as s:
        await s.execute(
            update(BulkRunRow)
            .where(BulkRunRow.id == run_id)
            .values(status="running", lease_owner="another-process",
                    lease_until=datetime.now(UTC) + timedelta(minutes=5))
        )  # fmt: skip
        await s.commit()
    assert await _status(run_id) == "running"  # another live process may hold it
    async with get_sessionmaker()() as s:
        await s.execute(
            update(BulkRunRow)
            .where(BulkRunRow.id == run_id)
            .values(lease_until=datetime.now(UTC) - timedelta(seconds=1))
        )
        await s.commit()
    assert await _status(run_id) == "interrupted"
    assert await bulk.recover_interrupted() == 0


# --------------------------------------------------------------------------- retry (US3)
async def test_retry_reruns_only_the_failed_targets(session, provider) -> None:
    run_id = await _plan(session, ("c1",))
    provider.fail[("c1", "r1")] = RuntimeError("provider exploded")
    await bulk.confirm(session, run_id, "operator")
    await _finish(run_id)
    targets = await _targets(run_id)
    assert (targets[("c1", "r1")].state, targets[("c1", "r1")].outcome) == (
        "failed",
        "provider_error",
    )
    assert targets[("c1", "r1")].audit_id is not None  # spec 009 audited the failure

    del provider.fail[("c1", "r1")]
    await bulk.retry(session, run_id, "operator")
    await _finish(run_id)
    assert provider.corrected(("c1", "r1")) == 2
    assert provider.corrected(("c1", "r2")) == provider.corrected(("c1", "r3")) == 1
    with pytest.raises(BulkError) as err:
        await bulk.retry(session, run_id, "operator")
    assert err.value.code == "nothing_to_do"


# --------------------------------------------------------------------- revalidation (US2)
async def test_execution_revalidates_every_target_and_writes_nothing_it_should_not(
    session, provider
) -> None:
    run_id = await _plan(session)
    # Between plan and confirm the world moves:
    async with get_sessionmaker()() as s:
        await s.execute(  # c1 loses its write grant
            update(ConnectionRow).where(ConnectionRow.id == "c1")
            .values(granted_capabilities=["read_files", "deep_link"])
        )  # fmt: skip
        await s.execute(  # c2/r1 now passes
            update(RepoRow).where(RepoRow.connection_id == "c2", RepoRow.id == "r1")
            .values(fails=[])
        )  # fmt: skip
        await s.execute(  # c2/r2 now suppresses the check
            update(RepoRow).where(RepoRow.connection_id == "c2", RepoRow.id == "r2")
            .values(suppressions={CHECK: "n/a"})
        )  # fmt: skip
        await s.execute(  # c3/r1 is no longer watched
            RepoRow.__table__.delete().where(RepoRow.connection_id == "c3", RepoRow.id == "r1")
        )
        await s.commit()
    provider.content[("c2", "r3")] = 2  # c2/r3's file changed since the preview

    await bulk.confirm(session, run_id, "operator")
    await _finish(run_id)
    targets = await _targets(run_id)
    outcome = {k: (t.state, t.outcome) for k, t in targets.items()}
    for r in ("r1", "r2", "r3"):
        assert outcome[("c1", r)] == ("skipped", "permission_revoked")
        assert targets[("c1", r)].deep_link_url
    assert outcome[("c2", "r1")] == ("skipped", "finding_resolved")
    assert outcome[("c2", "r2")] == ("skipped", "suppressed")
    assert outcome[("c2", "r3")] == ("skipped", "plan_changed")
    assert outcome[("c3", "r1")] == ("skipped", "repo_removed")
    assert outcome[("c3", "r2")] == ("succeeded", "pr_opened")
    corrected = {(c[1], c[2]) for c in provider.calls if c[0] == "correct"}
    assert corrected == {("c3", "r2"), ("c3", "r3")}  # nothing else was written


async def test_a_correction_being_applied_elsewhere_is_not_written_again(session, provider) -> None:
    run_id = await _plan(session, ("c1",))
    async with get_sessionmaker()() as s:  # a single-repo click is mid-write on c1/r1
        await repo_store.upsert_remediation(
            s, connection_id="c1", repo_id="r1", check_id=CHECK, kind="config_pr", state="working"
        )
        await s.commit()
    await bulk.confirm(session, run_id, "operator")
    await _finish(run_id)
    r1 = (await _targets(run_id))[("c1", "r1")]
    # Not "finding resolved" (it is not) and not a second write.
    assert (r1.state, r1.outcome) == ("skipped", "in_flight")
    assert provider.corrected(("c1", "r1")) == 0


async def test_an_interrupted_run_can_be_abandoned(session, provider, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "bulk_concurrency", 1)
    run_id = await _plan(session, ("c1",))
    provider.hold.add(("c1", "r1"))
    await bulk.confirm(session, run_id, "operator")
    await _until(lambda: provider.in_flight["c1"] == 1)
    await bulk.shutdown()
    assert await _status(run_id) == "interrupted"
    await bulk.cancel(session, run_id, "operator")
    assert await _status(run_id) == "cancelled"
    targets = await _targets(run_id)
    assert {t.state for t in targets.values()} == {"cancelled"}
    with pytest.raises(BulkError) as err:
        await bulk.resume(session, run_id, "operator")
    assert err.value.code == "invalid_state"


async def test_a_connection_removed_before_resume_is_skipped(
    session, provider, monkeypatch
) -> None:
    monkeypatch.setattr(get_settings(), "bulk_concurrency", 1)
    run_id = await _plan(session, ("c1",))
    provider.hold.add(("c1", "r1"))
    await bulk.confirm(session, run_id, "operator")
    await _until(lambda: provider.in_flight["c1"] == 1)
    await bulk.shutdown()
    provider.hold.clear()
    async with get_sessionmaker()() as s:
        await repo_store.delete_connection(s, "c1")
    await bulk.resume(session, run_id, "operator")
    await _finish(run_id)
    targets = await _targets(run_id)
    assert {(t.state, t.outcome) for t in targets.values()} == {("skipped", "connection_removed")}
    assert {t.connection_label for t in targets.values()} == {"gh:c1"}


# -------------------------------------------------------------------- attribution (US4)
async def test_a_secret_echoed_by_the_provider_is_redacted_everywhere(session, provider) -> None:
    run_id = await _plan(session, ("c1",))
    provider.fail[("c1", "r1")] = ValueError(
        f"refused token {TOKEN} at https://x-access-token:{TOKEN}@provider.test/c1/r1"
    )
    await bulk.confirm(session, run_id, "operator")
    await _finish(run_id)
    target = (await _targets(run_id))[("c1", "r1")]
    assert target.state == "failed" and target.detail
    assert TOKEN not in target.detail and "[redacted]" in target.detail
    audit = (
        await session.execute(select(AuditRow).where(AuditRow.id == target.audit_id))
    ).scalar_one()
    assert TOKEN not in audit.result and audit.actor == "operator"


# ------------------------------------------------------------------ lifecycle guards
async def test_only_one_run_executes_at_a_time(session, provider) -> None:
    first = await _plan(session, ("c1",))
    second = await _plan(session, ("c2",))
    provider.hold.add(("c1", "r1"))
    await bulk.confirm(session, first, "operator")
    with pytest.raises(BulkError) as err:
        await bulk.confirm(session, second, "operator")
    assert err.value.code == "bulk_run_active"
    provider.hold.clear()
    await _finish(first)
    await bulk.confirm(session, second, "operator")
    await _finish(second)
    assert await _status(second) == "completed"


async def test_bulk_writes_disabled_still_plans_but_refuses_to_write(
    session, provider, monkeypatch
) -> None:
    monkeypatch.setattr(get_settings(), "bulk_writes", False)
    run_id = await _plan(session, ("c1",))
    with pytest.raises(BulkError) as err:
        await bulk.confirm(session, run_id, "operator")
    assert err.value.code == "bulk_writes_disabled"
    assert [c for c in provider.calls if c[0] == "correct"] == []


async def test_an_old_plan_must_be_planned_again(session, provider) -> None:
    run_id = await _plan(session, ("c1",))
    async with get_sessionmaker()() as s:
        await s.execute(
            update(BulkRunRow)
            .where(BulkRunRow.id == run_id)
            .values(created_at=datetime.now(UTC) - timedelta(minutes=61))
        )
        await s.commit()
    with pytest.raises(BulkError) as err:
        await bulk.confirm(session, run_id, "operator")
    assert err.value.code == "plan_expired"


async def test_a_report_tier_check_is_not_bulk_eligible(session, provider) -> None:
    report = next(c for c in all_checks() if c.tier.value == "report")
    with pytest.raises(BulkError) as err:
        await bulk.create_plan(
            session, check_id=report.id, connection_ids=None, targets=None, actor="op"
        )
    assert err.value.code == "not_bulk_eligible" and err.value.status == 422


async def test_plans_are_capped_and_explicit_targets_are_deduplicated(
    session, provider, monkeypatch
) -> None:
    monkeypatch.setattr(bulk, "MAX_TARGETS", 2)
    run_id = await bulk.create_plan(
        session, check_id=CHECK, connection_ids=None, actor="op",
        targets=[("c1", "r1"), ("c1", "r1"), ("c1", "r2"), ("c1", "r3"), ("zz", "r1")],
    )  # fmt: skip
    targets = await _targets(run_id)
    assert len(targets) == 4
    assert targets[("c1", "r3")].exclusion_reason == "over_limit"
    assert targets[("zz", "r1")].exclusion_reason == "not_found"
    assert sum(t.disposition == "included" for t in targets.values()) == 2


def test_settings_patch_kind_is_a_write_kind() -> None:
    assert RemediationKind.settings_patch in bulk.WRITE_KINDS
