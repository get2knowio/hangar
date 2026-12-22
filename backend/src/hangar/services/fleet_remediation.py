"""Safe bulk remediation — one check across a filtered fleet (spec 011).

Two phases, both explicit operator actions:

1. **Plan** (:func:`create_plan`): enumerate every in-scope ``(connection, repo)`` target for one
   check, preview each eligible one through spec 009's single-repo
   :meth:`~hangar.domain.remediation.RemediationService.preview` (exact PR or settings change,
   side effects, ``plan_digest``), and record every other target as an exclusion with a
   structured reason. Nothing is written to any provider and nothing is audited, except a
   change in a connection's credential state that a preview observed (#256).
2. **Execute** (:func:`confirm`, :func:`resume`, :func:`retry`): act on exactly the frozen,
   included targets — never re-enumerating the filter — revalidating each one and delivering it
   through :meth:`RemediationService.remediate` with its frozen digest, so every spec 009
   guarantee (review branch + PR only, PR/branch reuse, audited attempts, ``plan_changed``)
   holds per target.

Bounds: one run executes per instance; a connection's targets run strictly one at a time; at
most ``HANGAR_BULK_CONCURRENCY`` connections in parallel; a connection whose provider-reported
quota is at the bulk floor (half the poller's reserve, #229) is deferred, as is one that answers
with a rate limit or refuses the connection's credential (#256). History is durable
(``bulk_runs`` / ``bulk_targets``) and every count is computed from it on read.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.config import get_settings
from hangar.domain.checks import CATALOG
from hangar.domain.models import (
    AuditOutcome,
    BulkOutcome,
    BulkRunStatus,
    BulkTargetState,
    Determination,
    ExclusionReason,
    ProviderConnection,
    RemediationKind,
    Repo,
    kind_for_tier,
)
from hangar.domain.policy import determination
from hangar.domain.remediation import (
    CREDENTIAL_REJECTED_REASON,
    CorrectionFailed,
    PlanChanged,
    ReadOnlyCollapse,
    RemediationService,
    resolve_kind,
)
from hangar.logging_redaction import redact_detail
from hangar.persistence import bulk_store
from hangar.persistence import repositories as repo_store
from hangar.persistence.crypto import CredentialEncryptionError, CredentialMissingError
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import BulkRunRow, BulkTargetRow, ConnectionRow
from hangar.providers.base import (
    ContentUnsafe,
    CorrectionPlan,
    ProviderCredentialRejected,
    ProviderRateLimited,
    QuotaState,
    RepoProvider,
)
from hangar.providers.registry import provider_for
from hangar.services import audit
from hangar.services.connections import attach_credential

log = structlog.get_logger(__name__)

WRITE_KINDS = frozenset({RemediationKind.config_pr, RemediationKind.settings_patch})
MAX_TARGETS = 100  # per run (D13); the same figure as the poller's per-cycle repo cap
PLAN_TTL = timedelta(minutes=60)  # a plan must be confirmed while what was reviewed is recent
TARGET_TIMEOUT_SECONDS = 300.0  # backstop per target; provider requests have their own timeouts
LEASE = timedelta(seconds=600)  # longer than one target can take, renewed before each target

# This process's identity for leases (restart detection, D7).
PROCESS_TOKEN = uuid.uuid4().hex
_ACTIVE: dict[str, asyncio.Task[None]] = {}

_ACTIVE_STATUSES = (BulkRunStatus.running.value, BulkRunStatus.cancelling.value)
# Outcomes of a failed attempt after which an open PR found on retry was created by that attempt.
_FAILED_ATTEMPT = frozenset(
    {
        BulkOutcome.timeout.value,
        BulkOutcome.provider_error.value,
        BulkOutcome.interrupted.value,
        BulkOutcome.error.value,
        BulkOutcome.rate_limited.value,
    }
)
# A target the provider refused for the connection's credential (#256), and one of the same
# connection deferred after it. Neither carries a status code or the provider's error body.
_CREDENTIAL_DETAIL = CREDENTIAL_REJECTED_REASON
_CREDENTIAL_DEFERRED_DETAIL = (
    "deferred: not attempted; the provider refused this connection's credential on an earlier "
    "target. Replace the credential or reconnect, then retry"
)
_TIMEOUT_DETAIL = (
    "The provider did not answer in time; it may have accepted the change. A retry reuses "
    "Hangar's review branch and any pull request it opened."
)


class BulkError(Exception):
    """A refused bulk operation, with a structured code the API returns (never parsed text)."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def _now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------------------- shared helpers
def quota_floor_reached(provider: RepoProvider, connection: ProviderConnection) -> bool:
    """Whether the provider-reported quota is at the bulk floor (D6).

    The floor is half the poller's reserve (``limit − round(limit × sync_quota_share)``), so a
    bulk run never takes the connection below what is kept for single-repo actions and agent
    verification. Only a provider that reports a quota is bounded this way; Hangar never
    guesses one.
    """
    quota_of = getattr(provider, "quota", None)
    quota = quota_of(connection) if quota_of is not None else None
    if not isinstance(quota, QuotaState):
        return False
    if quota.reset_at is not None and quota.reset_at <= _now():
        return False  # that window has reset; the report no longer describes the quota
    reserve = quota.limit - round(quota.limit * get_settings().sync_quota_share)
    return quota.remaining <= reserve // 2


def plan_summary(plan: CorrectionPlan) -> dict[str, Any]:
    """The frozen preview a target carries: spec 009's preview without the full content."""
    return {
        "kind": plan.kind.value,
        "simulated": plan.simulated,
        "path": plan.path,
        "base_branch": plan.base_branch,
        "base_revision": plan.base_revision,
        "branch": plan.branch,
        "title": plan.title,
        "existing": plan.existing,
        "diff": plan.diff,
        "settings": [
            {"name": c.name, "label": c.label, "current": c.current, "proposed": c.proposed}
            for c in plan.settings
        ],
        "side_effects": list(plan.side_effects),
        "deep_link_url": plan.deep_link_url,
        "existing_pr_number": plan.existing_pr_number,
        "existing_pr_url": plan.existing_pr_url,
        "branch_exists": plan.branch_exists,
    }


def _short(exc: BaseException) -> str:
    """A bounded, credential-free description of an unexpected failure."""
    if isinstance(exc, (ContentUnsafe, ValueError, LookupError)):
        return redact_detail(str(exc))
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return redact_detail(type(exc).__name__ + (f" (HTTP {status})" if status else ""))


def _chain(exc: BaseException | None) -> list[BaseException]:
    seen: list[BaseException] = []
    while exc is not None and exc not in seen:
        seen.append(exc)
        exc = exc.__cause__ or exc.__context__
    return seen


def _status_of(chain: list[BaseException]) -> int | None:
    for e in chain:
        status = getattr(getattr(e, "response", None), "status_code", None)
        if isinstance(status, int):
            return status
    return None


def _connection_and_provider(
    row: ConnectionRow,
) -> tuple[ProviderConnection, RepoProvider | None, str | None]:
    """The connection with its credential attached, and its provider — or why not."""
    connection = row.to_domain()
    try:
        attach_credential(connection, row)
        return connection, provider_for(connection), None
    except (CredentialMissingError, CredentialEncryptionError) as exc:
        return connection, None, redact_detail(str(exc))


async def _bounded_by_connection(
    groups: dict[str, list[int]], work: Callable[[str, list[int]], Awaitable[None]]
) -> None:
    """Run ``work`` per connection group: serial inside a group, ``bulk_concurrency`` groups
    at once (D6)."""
    sem = asyncio.Semaphore(get_settings().bulk_concurrency)

    async def one(conn_id: str, seqs: list[int]) -> None:
        async with sem:
            await work(conn_id, seqs)

    await asyncio.gather(*(one(c, s) for c, s in groups.items()))


# ----------------------------------------------------------------------------- planning (US1)
async def create_plan(
    session: AsyncSession,
    *,
    check_id: str,
    connection_ids: list[str] | None,
    targets: list[tuple[str, str]] | None,
    actor: str,
) -> str:
    """Freeze a reviewed plan for ``check_id`` over the filter; return the run id.

    Raises ``KeyError`` for an unknown check and :class:`BulkError` (422) for a check that
    has nothing to change in bulk.
    """
    check = CATALOG[check_id]
    kind = kind_for_tier(check.tier)
    if kind not in WRITE_KINDS:
        raise BulkError(
            "not_bulk_eligible",
            f"'{check.label}' is a {kind.value.replace('_', '-')} check: there is nothing to "
            "change in bulk. Use the repository page for it.",
            status=422,
        )
    policy = await repo_store.get_policy(session)
    if not policy.is_enabled(check_id):
        raise BulkError("check_disabled", f"'{check.label}' is disabled in the policy.", 422)

    scope = set(connection_ids) if connection_ids else None
    all_rows = (await session.execute(select(ConnectionRow))).scalars().all()
    conn_rows = {r.id: r for r in all_rows if scope is None or r.id in scope}
    # Enumerate once, in a deterministic (connection, repo) order; a duplicate pair is one target.
    if targets:
        # Fail closed: an explicit target outside the requested connection scope is a caller
        # error, never something to drop quietly (the operator would review a different set
        # than the one they asked for).
        outside = sorted({t[0] for t in targets if scope is not None and t[0] not in scope})
        if outside:
            raise BulkError(
                "target_out_of_scope",
                "Targets name connections outside the requested scope: " + ", ".join(outside),
                422,
            )
        wanted = list(targets)
    else:
        wanted = []
        for conn_id in conn_rows:
            wanted += [(conn_id, r.id) for r in await repo_store.list_repos(session, conn_id)]
    pairs = sorted(set(wanted))

    run_id = uuid.uuid4().hex
    now = _now()
    rows: list[BulkTargetRow] = []
    to_preview: dict[str, list[int]] = {}
    overlay = await repo_store.remediation_map(session)
    connections: dict[str, tuple[ProviderConnection, RepoProvider | None, str | None]] = {}
    repos: dict[int, Repo] = {}
    included = 0
    for seq, (conn_id, repo_id) in enumerate(pairs):
        conn_row = conn_rows.get(conn_id)
        row = BulkTargetRow(
            run_id=run_id,
            seq=seq,
            connection_id=conn_id,
            connection_label=conn_row.label if conn_row is not None else conn_id,
            repo_id=repo_id,
            disposition="excluded",
            state=BulkTargetState.excluded.value,
            attempts=0,
        )
        rows.append(row)
        repo = await repo_store.get_repo(session, repo_id, conn_id) if conn_row else None
        if conn_row is None or repo is None:
            row.exclusion_reason = ExclusionReason.not_found.value
            row.detail = "connection not found" if conn_row is None else "repository not found"
            continue
        if conn_id not in connections:
            connections[conn_id] = _connection_and_provider(conn_row)
        connection, provider, cred_error = connections[conn_id]
        det, _ = determination(repo, check_id, overlay)
        if det is Determination.suppressed:
            row.exclusion_reason = ExclusionReason.suppressed.value
            row.detail = redact_detail(repo.suppressions.get(check_id) or "suppressed")
            continue
        if det is Determination.not_applicable:
            # The check does not apply to this repository (spec 018): nothing to fix.
            row.exclusion_reason = ExclusionReason.not_applicable.value
            row.detail = "the check does not apply to this repository"
            continue
        if det in (Determination.pending, Determination.working):
            row.exclusion_reason = ExclusionReason.in_flight.value
            existing = await repo_store.get_remediation(session, conn_id, repo_id, check_id)
            row.pr_url = existing.pr_url if existing is not None else None
            continue
        if det is not Determination.fail:
            row.exclusion_reason = ExclusionReason.not_failing.value
            row.detail = f"current finding: {det.value}"
            continue
        if provider is None:
            row.exclusion_reason = ExclusionReason.credential_unavailable.value
            row.detail = cred_error
            continue
        if resolve_kind(check_id, connection) is not kind or not connection.writes:
            row.exclusion_reason = ExclusionReason.read_only.value
            row.deep_link_url = provider.deep_link(connection, repo, check_id)
            continue
        if included >= MAX_TARGETS:
            row.exclusion_reason = ExclusionReason.over_limit.value
            row.detail = f"a bulk run covers at most {MAX_TARGETS} repositories"
            continue
        included += 1
        repos[seq] = repo
        to_preview.setdefault(conn_id, []).append(seq)

    by_seq = {r.seq: r for r in rows}

    async def preview_connection(conn_id: str, seqs: list[int]) -> None:
        connection, provider, _ = connections[conn_id]
        if provider is None:  # pragma: no cover - only credentialed connections are queued
            return
        service = RemediationService(provider)
        refused = False
        async with get_sessionmaker()() as s:
            for seq in seqs:
                row = by_seq[seq]
                if refused:
                    # The provider refused this connection's credential on an earlier preview:
                    # every read through it would be refused too, so none is sent (#256).
                    row.exclusion_reason = ExclusionReason.credential_rejected.value
                    row.detail = _CREDENTIAL_DETAIL
                    continue
                if quota_floor_reached(provider, connection):
                    row.exclusion_reason = ExclusionReason.quota_reserve.value
                    row.detail = "the provider's request quota is at the bulk floor"
                    continue
                try:
                    plan = await service.preview(
                        s, connection=connection, repo=repos[seq], check_id=check_id, kind=kind
                    )
                except ProviderCredentialRejected:
                    # Recorded on the connection by spec 009's service, as reads are (#256).
                    refused = True
                    row.exclusion_reason = ExclusionReason.credential_rejected.value
                    row.detail = _CREDENTIAL_DETAIL
                    continue
                except Exception as exc:  # noqa: BLE001 - one target's failure is its own
                    row.exclusion_reason = ExclusionReason.preview_failed.value
                    row.detail = (
                        "rate-limited by the provider"
                        if isinstance(exc, ProviderRateLimited)
                        else _short(exc)
                    )
                    continue
                if plan.existing_pr_number is not None:
                    row.exclusion_reason = ExclusionReason.pr_already_open.value
                    row.pr_url = plan.existing_pr_url
                    continue
                row.disposition = "included"
                row.exclusion_reason = None
                row.state = BulkTargetState.pending.value
                row.plan = plan_summary(plan)
                row.plan_digest = plan.digest

    await _bounded_by_connection(to_preview, preview_connection)

    run = BulkRunRow(
        id=run_id,
        check_id=check_id,
        kind=kind.value,
        connection_ids=sorted(scope) if scope is not None else None,
        requested_targets=(
            [{"connection_id": c, "repo_id": r} for c, r in targets] if targets else None
        ),
        status=BulkRunStatus.planned.value,
        planned_by=actor,
        created_at=now,
        updated_at=now,
    )
    await bulk_store.add_run(session, run, rows)
    log.info(
        "bulk.planned",
        run=run_id,
        check=check_id,
        actor=actor,
        targets=len(rows),
        included=sum(1 for r in rows if r.disposition == "included"),
    )
    return run_id


# ------------------------------------------------------------------- restart detection (D7)
def is_active_here(run_id: str) -> bool:
    task = _ACTIVE.get(run_id)
    return task is not None and not task.done()


async def refresh(session: AsyncSession, run: BulkRunRow) -> BulkRunRow:
    """Mark ``run`` interrupted when its executor is gone (never calls a provider)."""
    if run.status not in _ACTIVE_STATUSES or is_active_here(run.id):
        return run
    lease_until = bulk_store.aware(run.lease_until)
    if run.lease_owner != PROCESS_TOKEN and lease_until is not None and lease_until > _now():
        return run  # another live process may hold it
    await _mark_interrupted(session, run)
    fresh = await bulk_store.get_run(session, run.id)
    return fresh if fresh is not None else run


async def _mark_interrupted(session: AsyncSession, run: BulkRunRow) -> None:
    was_cancelling = run.status == BulkRunStatus.cancelling.value
    if was_cancelling:
        # Cancel was asked for: honour it. The in-flight target's outcome is unknown, so it
        # becomes a retryable failure, never a success.
        await bulk_store.mark_running_failed(session, run.id, BulkOutcome.interrupted.value)
        await bulk_store.cancel_pending(session, run.id)
        await bulk_store.transition_run(
            session,
            run.id,
            from_=_ACTIVE_STATUSES,
            status=BulkRunStatus.cancelled.value,
            finished_at=_now(),
            lease_owner=None,
            lease_until=None,
        )
    else:
        await bulk_store.requeue(
            session,
            run.id,
            from_state=BulkTargetState.running,
            outcome=BulkOutcome.interrupted.value,
        )
        await bulk_store.transition_run(
            session,
            run.id,
            from_=_ACTIVE_STATUSES,
            status=BulkRunStatus.interrupted.value,
            lease_owner=None,
            lease_until=None,
        )
    log.warning("bulk.interrupted", run=run.id, was_cancelling=was_cancelling)


async def recover_interrupted() -> int:
    """At startup: every run left executing belongs to a process that is gone (one Hangar
    process serves a database — the poller assumes the same). Returns how many were marked."""
    async with get_sessionmaker()() as s:
        runs = [r for r in await bulk_store.active_runs(s) if not is_active_here(r.id)]
        for run in runs:
            await _mark_interrupted(s, run)
    return len(runs)


async def shutdown() -> None:
    """Cancel executors (a redeploy behaves like a crash) and mark their runs interrupted."""
    tasks = [t for t in _ACTIVE.values() if not t.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _ACTIVE.clear()
    await recover_interrupted()


# -------------------------------------------------------------------- lifecycle (US2, US3)
async def _other_active(session: AsyncSession, run_id: str) -> bool:
    for other in await bulk_store.active_runs(session):
        if other.id == run_id:
            continue
        other = await refresh(session, other)
        if other.status in _ACTIVE_STATUSES:
            return True
    return False


def _require_writes() -> None:
    if not get_settings().bulk_writes:
        raise BulkError(
            "bulk_writes_disabled",
            "Bulk writes are disabled on this instance (HANGAR_BULK_WRITES=false). The plan "
            "can still be reviewed; fix repositories one at a time from their pages.",
        )


async def load(session: AsyncSession, run_id: str) -> BulkRunRow:
    run = await bulk_store.get_run(session, run_id)
    if run is None:
        raise BulkError("not_found", "bulk run not found", status=404)
    return await refresh(session, run)


async def _start(
    session: AsyncSession, run: BulkRunRow, *, from_: str, actor: str, **values: Any
) -> None:
    if await _other_active(session, run.id):
        raise BulkError("bulk_run_active", "Another bulk run is in progress; wait for it.")
    if not await bulk_store.transition_run(
        session,
        run.id,
        from_=(from_,),
        status=BulkRunStatus.running.value,
        finished_at=None,
        lease_owner=PROCESS_TOKEN,
        lease_until=_now() + LEASE,
        **values,
    ):
        raise BulkError("invalid_state", "The run changed state; reload it.")
    if await _other_active(session, run.id):  # lost a race with another start: back off
        await bulk_store.transition_run(
            session,
            run.id,
            from_=(BulkRunStatus.running.value,),
            status=from_,
            lease_owner=None,
            lease_until=None,
        )
        raise BulkError("bulk_run_active", "Another bulk run is in progress; wait for it.")
    _ACTIVE[run.id] = asyncio.get_running_loop().create_task(_execute(run.id, actor))
    log.info("bulk.started", run=run.id, actor=actor, from_status=from_)


async def confirm(session: AsyncSession, run_id: str, actor: str) -> None:
    """The operator's consent to the frozen plan: start executing it."""
    _require_writes()
    run = await load(session, run_id)
    if run.status != BulkRunStatus.planned.value:
        raise BulkError(
            "invalid_state", f"Only a planned run can be confirmed (it is {run.status})."
        )
    created = bulk_store.aware(run.created_at)
    if created is not None and _now() > created + PLAN_TTL:
        raise BulkError(
            "plan_expired", "This plan is more than an hour old. Plan again to review it afresh."
        )
    if not await bulk_store.has_state(session, run_id, BulkTargetState.pending):
        raise BulkError("nothing_to_do", "The plan has no target to change.")
    await _start(
        session,
        run,
        from_=BulkRunStatus.planned.value,
        actor=actor,
        confirmed_by=actor,
        confirmed_at=_now(),
    )


async def resume(session: AsyncSession, run_id: str, actor: str) -> None:
    """Continue an interrupted run's pending targets (never automatic: a person acts)."""
    _require_writes()
    run = await load(session, run_id)
    if run.status != BulkRunStatus.interrupted.value:
        raise BulkError(
            "invalid_state", f"Only an interrupted run can be resumed (it is {run.status})."
        )
    if not await bulk_store.has_state(session, run_id, BulkTargetState.pending):
        raise BulkError("nothing_to_do", "No target is waiting to run.")
    await _start(session, run, from_=BulkRunStatus.interrupted.value, actor=actor)


async def retry(session: AsyncSession, run_id: str, actor: str) -> None:
    """Re-queue ONLY the failed targets (FR-008); everything else is left as recorded."""
    _require_writes()
    run = await load(session, run_id)
    retryable = (
        BulkRunStatus.completed.value,
        BulkRunStatus.cancelled.value,
        BulkRunStatus.interrupted.value,
    )
    if run.status not in retryable:
        raise BulkError("invalid_state", f"A {run.status} run cannot be retried.")
    if not await bulk_store.has_state(session, run_id, BulkTargetState.failed):
        raise BulkError("nothing_to_do", "No target failed.")
    if await _other_active(session, run.id):
        raise BulkError("bulk_run_active", "Another bulk run is in progress; wait for it.")
    await bulk_store.requeue(session, run_id, from_state=BulkTargetState.failed)
    await _start(session, run, from_=run.status, actor=actor)


async def cancel(session: AsyncSession, run_id: str, actor: str) -> None:
    """Stop starting targets; the in-flight one finishes and is recorded (FR-007)."""
    run = await load(session, run_id)
    if run.status == BulkRunStatus.planned.value:
        await bulk_store.cancel_pending(session, run_id)
        await bulk_store.transition_run(
            session,
            run_id,
            from_=(BulkRunStatus.planned.value,),
            status=BulkRunStatus.cancelled.value,
            finished_at=_now(),
        )
    elif run.status == BulkRunStatus.running.value:
        await bulk_store.transition_run(
            session,
            run_id,
            from_=(BulkRunStatus.running.value,),
            status=BulkRunStatus.cancelling.value,
        )
    elif run.status == BulkRunStatus.interrupted.value:
        # Abandon what the crash left pending; recorded outcomes stay as they are.
        await bulk_store.cancel_pending(session, run_id)
        await bulk_store.transition_run(
            session,
            run_id,
            from_=(BulkRunStatus.interrupted.value,),
            status=BulkRunStatus.cancelled.value,
            finished_at=_now(),
        )
    elif run.status != BulkRunStatus.cancelling.value:
        raise BulkError("invalid_state", f"A {run.status} run cannot be cancelled.")
    log.info("bulk.cancel_requested", run=run_id, actor=actor)


# ----------------------------------------------------------------------- execution (US2)
@dataclass(slots=True)
class _Result:
    state: BulkTargetState
    outcome: BulkOutcome
    pr_url: str | None = None
    deep_link_url: str | None = None
    audit_id: int | None = None
    detail: str | None = None
    defer: bool = False  # stop this connection's remaining targets (quota / rate limit)


async def _execute(run_id: str, actor: str) -> None:
    sm = get_sessionmaker()
    final: BulkRunStatus | None = None
    try:
        async with sm() as s:
            groups: dict[str, list[int]] = {}
            for t in await bulk_store.list_targets(s, run_id):
                if t.state == BulkTargetState.pending.value:
                    groups.setdefault(t.connection_id, []).append(t.seq)

        async def work(conn_id: str, seqs: list[int]) -> None:
            for i, seq in enumerate(seqs):
                async with sm() as s:
                    current = await bulk_store.get_run(s, run_id)
                    if current is None or current.status != BulkRunStatus.running.value:
                        return  # cancelling: start nothing new
                    await bulk_store.set_run(s, run_id, lease_until=_now() + LEASE)
                result = await _execute_target(run_id, seq, actor)
                if result is not None and result.defer:
                    await _defer_rest(run_id, seqs[i + 1 :], result, actor)
                    return

        await _bounded_by_connection(groups, work)
        async with sm() as s:
            run = await bulk_store.get_run(s, run_id)
            if run is not None and run.status == BulkRunStatus.cancelling.value:
                await bulk_store.cancel_pending(s, run_id)
                final = BulkRunStatus.cancelled
            else:
                final = BulkRunStatus.completed
            await bulk_store.transition_run(
                s,
                run_id,
                from_=_ACTIVE_STATUSES,
                status=final.value,
                finished_at=_now(),
                lease_owner=None,
                lease_until=None,
            )
        log.info("bulk.finished", run=run_id, status=final.value)
    except asyncio.CancelledError:
        raise  # shutdown: ``shutdown`` marks the run interrupted
    except Exception as exc:  # noqa: BLE001 - never leave a run looking alive on a bug
        log.error("bulk.executor_failed", run=run_id, error=_short(exc))
        async with sm() as s:
            run = await bulk_store.get_run(s, run_id)
            if run is not None and run.status in _ACTIVE_STATUSES:
                await _mark_interrupted(s, run)
    finally:
        _ACTIVE.pop(run_id, None)


async def _defer_rest(run_id: str, seqs: list[int], cause: _Result, actor: str) -> None:
    detail: dict[str, str] = {}
    if cause.outcome is BulkOutcome.credential_rejected:
        # The connection's credential is the cause, not the target: every remaining write
        # through it would be refused too, so none is sent (#256).
        why = "credential rejected"
        detail["detail"] = _CREDENTIAL_DEFERRED_DETAIL
    elif cause.outcome is BulkOutcome.rate_limited:
        why = "rate-limited"
    else:
        why = "at its quota floor"
    async with get_sessionmaker()() as s:
        for seq in seqs:
            if await bulk_store.defer_target(s, run_id, seq, cause.outcome.value, **detail):
                log.info("bulk.target_deferred", run=run_id, seq=seq, reason=why, actor=actor)


async def _execute_target(run_id: str, seq: int, actor: str) -> _Result | None:
    async with get_sessionmaker()() as s:
        previous = await bulk_store.get_target(s, run_id, seq)
        prior_outcome = previous.outcome if previous is not None else None
        if not await bulk_store.claim_target(s, run_id, seq, actor):
            return None
        target = await bulk_store.get_target(s, run_id, seq)
        run = await bulk_store.get_run(s, run_id)
        if target is None or run is None:  # pragma: no cover - claimed rows exist
            return None
        try:
            result = await asyncio.wait_for(
                _attempt(s, run, target, actor, prior_outcome), TARGET_TIMEOUT_SECONDS
            )
        except TimeoutError:
            await s.rollback()
            result = await _timed_out(s, run, target, actor)
        except Exception as exc:  # noqa: BLE001 - one target never aborts the run
            await s.rollback()
            log.warning("bulk.target_error", run=run_id, seq=seq, error=_short(exc))
            result = _Result(BulkTargetState.failed, BulkOutcome.error, detail=_short(exc))
        await bulk_store.finish_target(
            s,
            run_id,
            seq,
            state=result.state,
            outcome=result.outcome.value,
            pr_url=result.pr_url,
            deep_link_url=result.deep_link_url,
            audit_id=result.audit_id,
            detail=redact_detail(result.detail) if result.detail else None,
        )
        log.info(
            "bulk.target",
            run=run_id,
            seq=seq,
            connection=target.connection_id,
            repo=target.repo_id,
            state=result.state.value,
            outcome=result.outcome.value,
            actor=actor,
        )
        return result


async def _timed_out(
    session: AsyncSession, run: BulkRunRow, target: BulkTargetRow, actor: str
) -> _Result:
    """The per-target backstop fired mid-call: audit the attempt honestly (D8)."""
    entry = await audit.record_correction(
        session,
        actor=actor,
        connection_label=target.connection_label,
        repo_id=target.repo_id,
        check_label=CATALOG[run.check_id].label,
        result=f"Failed: {_TIMEOUT_DETAIL}"[:256],
        check_id=run.check_id,
        outcome=AuditOutcome.failed,
    )
    return _Result(
        BulkTargetState.failed, BulkOutcome.timeout, audit_id=entry.id, detail=_TIMEOUT_DETAIL
    )


async def _attempt(
    session: AsyncSession,
    run: BulkRunRow,
    target: BulkTargetRow,
    actor: str,
    prior_outcome: str | None,
) -> _Result:
    """Revalidate one target (D4), then deliver it through spec 009 with its frozen digest."""
    check_id = run.check_id
    kind = RemediationKind(run.kind)
    conn_row = await repo_store.get_connection_row(session, target.connection_id)
    if conn_row is None:
        return _Result(
            BulkTargetState.skipped,
            BulkOutcome.connection_removed,
            detail="the connection was removed after planning",
        )
    repo = await repo_store.get_repo(session, target.repo_id, target.connection_id)
    if repo is None:
        return _Result(
            BulkTargetState.skipped,
            BulkOutcome.repo_removed,
            detail="the repository is no longer watched by this connection",
        )
    connection, provider, cred_error = _connection_and_provider(conn_row)
    if provider is None:
        return _Result(
            BulkTargetState.failed, BulkOutcome.credential_unavailable, detail=cred_error
        )
    if resolve_kind(check_id, connection) is not kind or not connection.writes:
        return _Result(
            BulkTargetState.skipped,
            BulkOutcome.permission_revoked,
            deep_link_url=provider.deep_link(connection, repo, check_id),
            detail="the connection no longer grants the write this fix needs",
        )
    overlay, pr_urls, _ = await repo_store.remediation_map_and_pr_urls_for_repo(
        session, target.connection_id, target.repo_id
    )
    det, _ = determination(repo, check_id, overlay)
    if det is Determination.suppressed:
        return _Result(
            BulkTargetState.skipped,
            BulkOutcome.suppressed,
            detail="the repository now suppresses this check",
        )
    if det is Determination.not_applicable:
        return _Result(
            BulkTargetState.skipped,
            BulkOutcome.not_applicable,
            detail="the check no longer applies to this repository",
        )
    if det is Determination.pending:
        # A Hangar PR is recorded open (e.g. by this target's own earlier attempt): no write.
        return _Result(
            BulkTargetState.succeeded,
            BulkOutcome.pr_already_open,
            pr_url=pr_urls.get((target.connection_id, target.repo_id, check_id)),
        )
    if det is Determination.working:
        # Another correction for this check is being written right now: never a second one.
        return _Result(
            BulkTargetState.skipped,
            BulkOutcome.in_flight,
            detail="another correction for this check is being applied",
        )
    if det is not Determination.fail:
        return _Result(
            BulkTargetState.skipped,
            BulkOutcome.finding_resolved,
            detail=f"the finding is now {det.value}",
        )
    if quota_floor_reached(provider, connection):
        return _Result(
            BulkTargetState.failed,
            BulkOutcome.quota_reserve,
            defer=True,
            detail="deferred: the provider's request quota is at the bulk floor",
        )

    service = RemediationService(provider)
    try:
        outcome = await service.remediate(
            session,
            connection=connection,
            repo=repo,
            check_id=check_id,
            kind=kind,
            actor=actor,
            plan_digest=target.plan_digest,
        )
    except ReadOnlyCollapse as collapse:
        return _Result(
            BulkTargetState.skipped, BulkOutcome.read_only, deep_link_url=collapse.deep_link_url
        )
    except PlanChanged:
        return _Result(
            BulkTargetState.skipped,
            BulkOutcome.plan_changed,
            detail="the change that would be written differs from the reviewed plan; plan again",
        )
    except CorrectionFailed as failed:
        return _classify_failure(failed)

    if outcome.idempotent_hit:
        audit_id = None
        if prior_outcome in _FAILED_ATTEMPT:
            # The earlier attempt was recorded as failed, yet its PR exists: record the PR the
            # trail would otherwise never name (D8). One row, for an observation that happened.
            entry = await audit.record_correction(
                session,
                actor=actor,
                connection_label=connection.label,
                repo_id=repo.id,
                check_label=CATALOG[check_id].label,
                result=f"{outcome.result_text}: found open after an earlier attempt failed"[:256],
                pr_url=outcome.pr_url,
                check_id=check_id,
                outcome=AuditOutcome.pr_open,
            )
            audit_id = entry.id
        return _Result(
            BulkTargetState.succeeded,
            BulkOutcome.pr_already_open,
            pr_url=outcome.pr_url,
            audit_id=audit_id,
        )
    if outcome.outcome is AuditOutcome.partial:
        return _Result(
            BulkTargetState.failed,
            BulkOutcome.partial,
            audit_id=outcome.audit_id,
            detail=outcome.result_text,
        )
    mapped = {
        AuditOutcome.pr_opened: BulkOutcome.pr_opened,
        AuditOutcome.pr_reused: BulkOutcome.pr_reused,
        AuditOutcome.settings_applied: BulkOutcome.settings_applied,
        AuditOutcome.simulated: BulkOutcome.simulated,
    }
    if outcome.outcome in mapped:
        return _Result(
            BulkTargetState.succeeded,
            mapped[outcome.outcome],
            pr_url=outcome.pr_url,
            audit_id=outcome.audit_id,
        )
    return _Result(
        BulkTargetState.failed,
        BulkOutcome.error,
        audit_id=outcome.audit_id,
        detail=f"unexpected outcome: {outcome.result_text}",
    )


def _classify_failure(failed: CorrectionFailed) -> _Result:
    """Map an audited spec 009 failure to a bulk outcome from its STRUCTURED cause (D5)."""
    chain = _chain(failed)
    detail = str(failed)
    if failed.unsafe:
        return _Result(
            BulkTargetState.skipped,
            BulkOutcome.content_unsafe,
            audit_id=failed.audit_id,
            detail=detail,
        )
    if failed.credential_rejected:
        # The connection's credential, not this target: recorded on the connection by spec
        # 009's service (#256); the connection's remaining targets are deferred unsent.
        return _Result(
            BulkTargetState.failed,
            BulkOutcome.credential_rejected,
            defer=True,
            audit_id=failed.audit_id,
            detail=_CREDENTIAL_DETAIL,
        )
    if any(isinstance(e, ProviderRateLimited) for e in chain):
        return _Result(
            BulkTargetState.failed,
            BulkOutcome.rate_limited,
            defer=True,
            audit_id=failed.audit_id,
            detail="rate-limited by the provider",
        )
    if any(isinstance(e, (httpx.TimeoutException, TimeoutError)) for e in chain):
        return _Result(
            BulkTargetState.failed,
            BulkOutcome.timeout,
            audit_id=failed.audit_id,
            detail=_TIMEOUT_DETAIL,
        )
    if _status_of(chain) in (401, 403):
        return _Result(
            BulkTargetState.failed,
            BulkOutcome.permission_denied,
            audit_id=failed.audit_id,
            detail=f"the provider refused the credential ({detail})",
        )
    return _Result(
        BulkTargetState.failed, BulkOutcome.provider_error, audit_id=failed.audit_id, detail=detail
    )


# ------------------------------------------------------------------------- presentation
async def run_view(session: AsyncSession, run: BulkRunRow, *, with_targets: bool) -> dict:
    """The API shape of a run. Counts come from the target rows on this read (FR-010)."""
    summary, outcomes = (await bulk_store.counts(session, [run.id]))[run.id]
    targets = await bulk_store.list_targets(session, run.id) if with_targets else None
    return _view(run, summary, outcomes, targets)


async def list_view(session: AsyncSession, limit: int = 20) -> list[dict]:
    runs = [await refresh(session, r) for r in await bulk_store.list_runs(session, limit)]
    all_counts = await bulk_store.counts(session, [r.id for r in runs])
    return [_view(r, *all_counts[r.id], None) for r in runs]


def _iso(value: datetime | None) -> str | None:
    value = bulk_store.aware(value)
    return value.isoformat() if value is not None else None


def _view(
    run: BulkRunRow,
    summary: dict[str, int],
    outcomes: dict[str, int],
    targets: list[BulkTargetRow] | None,
) -> dict:
    writes = get_settings().bulk_writes
    created = bulk_store.aware(run.created_at)
    expires = created + PLAN_TTL if created is not None else None
    status = run.status
    check = CATALOG.get(run.check_id)
    pending = summary.get(BulkTargetState.pending.value, 0)
    view: dict[str, Any] = {
        "id": run.id,
        "check_id": run.check_id,
        "check_label": check.label if check else run.check_id,
        "kind": run.kind,
        "status": status,
        "connection_ids": run.connection_ids,
        "planned_by": run.planned_by,
        "confirmed_by": run.confirmed_by,
        "created_at": _iso(run.created_at),
        "confirmed_at": _iso(run.confirmed_at),
        "finished_at": _iso(run.finished_at),
        "expires_at": _iso(expires) if status == BulkRunStatus.planned.value else None,
        "summary": summary,
        "outcomes": outcomes,
        "total": sum(summary.values()),
        "included": sum(n for s, n in summary.items() if s != BulkTargetState.excluded.value),
        "bulk_writes_enabled": writes,
        "can_confirm": writes
        and status == BulkRunStatus.planned.value
        and expires is not None
        and _now() <= expires
        and pending > 0,
        "can_cancel": status
        in (
            BulkRunStatus.planned.value,
            BulkRunStatus.running.value,
            BulkRunStatus.interrupted.value,
        ),
        "can_resume": writes and status == BulkRunStatus.interrupted.value and pending > 0,
        "can_retry": writes
        and status
        in (
            BulkRunStatus.completed.value,
            BulkRunStatus.cancelled.value,
            BulkRunStatus.interrupted.value,
        )
        and summary.get(BulkTargetState.failed.value, 0) > 0,
    }
    if targets is not None:
        view["targets"] = [
            {
                "seq": t.seq,
                "connection_id": t.connection_id,
                "connection_label": t.connection_label,
                "repo_id": t.repo_id,
                "disposition": t.disposition,
                "exclusion_reason": t.exclusion_reason,
                "state": t.state,
                "outcome": t.outcome,
                "plan": t.plan,
                "plan_digest": t.plan_digest,
                "pr_url": t.pr_url,
                "deep_link_url": t.deep_link_url,
                "audit_id": t.audit_id,
                "attempts": t.attempts,
                "actor": t.actor,
                "detail": t.detail,
                "started_at": _iso(t.started_at),
                "finished_at": _iso(t.finished_at),
            }
            for t in targets
        ]
    return view
