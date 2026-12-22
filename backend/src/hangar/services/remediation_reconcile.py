"""Provider reconciliation of one remediation (spec 009, "Check with provider").

Replaces the local "Mark merged → pass" for live connections. Two kinds of evidence are
recorded SEPARATELY on the remediation row:

1. **Merge evidence** — the PR as the provider reports it: ``open``, ``merged`` (with the
   provider's merge time and merge commit) or ``closed`` without merging. For a settings
   change, the accepted write and its read-back stand in its place.
2. **Verification** — a fresh evaluation of the check made AFTER that evidence, with no
   remediation overlay: ``verified_pass``, ``still_failing``, ``unknown``, ``suppressed`` or
   ``unavailable``, with the time and revision of the read.

Only (2) with ``verified_pass`` makes the state ``verified``; and even then the finding's pass
comes from the snapshot itself (``Determination.verified_pass``), never from this row. A
provider outage changes nothing but the recorded error. Every event is audited with the actor.

A demo connection keeps the prototype's simulated merge (state ``fixed``, labelled simulated).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.domain.checks import CATALOG
from hangar.domain.models import (
    AuditOutcome,
    Determination,
    ProviderConnection,
    PrState,
    RemediationKind,
    RemediationState,
    Repo,
    UnknownReason,
    VerificationStatus,
)
from hangar.domain.policy import determination
from hangar.domain.remediation import SIMULATED, NoOpenPullRequest
from hangar.persistence import repositories as repo_store
from hangar.persistence.models import RemediationRow
from hangar.providers.base import ProviderCredentialRejected, RepoProvider
from hangar.services import audit
from hangar.services.connections import record_read_verdict
from hangar.services.verification import FreshReadError, fresh_read

log = structlog.get_logger(__name__)

PR_READ_TIMEOUT_SECONDS = 30.0

# One reconciliation per (connection, repo, check) at a time (process-local; one process).
_locks: dict[tuple[str, str, str], asyncio.Lock] = {}

_RECONCILABLE = frozenset(
    {
        RemediationState.pr_open.value,
        RemediationState.merged.value,
        RemediationState.pr_closed.value,
        RemediationState.applied.value,
        RemediationState.verified.value,
    }
)

_VERDICT = {
    Determination.verified_pass: VerificationStatus.verified_pass,
    Determination.fail: VerificationStatus.still_failing,
    Determination.suppressed: VerificationStatus.suppressed,
    Determination.not_applicable: VerificationStatus.not_applicable,
}


@dataclass(slots=True)
class ReconcileResult:
    row: RemediationRow
    determination: Determination
    unknown_reason: UnknownReason | None
    audit_ids: list[int] = field(default_factory=list)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


class _Recorder:
    def __init__(
        self,
        session: AsyncSession,
        actor: str,
        connection: ProviderConnection,
        repo: Repo,
        check_id: str,
        pr_url: str | None,
    ) -> None:
        self.session, self.actor, self.connection = session, actor, connection
        self.repo, self.check_id, self.pr_url = repo, check_id, pr_url
        self.ids: list[int] = []

    async def __call__(self, outcome: AuditOutcome, result: str) -> None:
        entry = await audit.record_correction(
            self.session,
            actor=self.actor,
            connection_label=self.connection.label,
            repo_id=self.repo.id,
            check_label=CATALOG[self.check_id].label,
            result=result[:256],
            pr_url=self.pr_url,
            check_id=self.check_id,
            outcome=outcome,
        )
        if entry.id is not None:
            self.ids.append(entry.id)


async def reconcile(
    session: AsyncSession,
    *,
    connection: ProviderConnection,
    provider: RepoProvider,
    repo: Repo,
    check_id: str,
    actor: str,
) -> ReconcileResult:
    """Reconcile one recorded remediation with the provider. Raises NoOpenPullRequest (409)
    when nothing reconcilable is recorded; never raises for a provider outage."""
    key = (connection.id, repo.id, check_id)
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        row = await repo_store.get_remediation(session, connection.id, repo.id, check_id)
        if row is None:
            raise NoOpenPullRequest(check_id)
        record = _Recorder(session, actor, connection, repo, check_id, row.pr_url)
        if connection.is_demo:
            await _simulate(session, row, record)
        else:
            await _reconcile_live(session, row, record, connection, provider, repo, check_id)
        fresh = await repo_store.get_repo(session, repo.id, connection.id) or repo
        det, reason = determination(fresh, check_id, None)
        return ReconcileResult(row, det, reason, record.ids)


async def _simulate(session: AsyncSession, row: RemediationRow, record: _Recorder) -> None:
    """Demo connection: the prototype's Mark merged, labelled simulated (no provider)."""
    if row.state != RemediationState.pr_open.value or row.kind != RemediationKind.config_pr:
        raise NoOpenPullRequest(record.check_id)
    now = datetime.now(UTC)
    row.state = RemediationState.fixed.value
    row.simulated = True
    row.pr_state = PrState.merged.value
    row.pr_checked_at = now
    row.updated_at = now
    await session.commit()
    await record(AuditOutcome.simulated, f"PR #{row.pr_number} merged ({SIMULATED})")


async def _reconcile_live(
    session: AsyncSession,
    row: RemediationRow,
    record: _Recorder,
    connection: ProviderConnection,
    provider: RepoProvider,
    repo: Repo,
    check_id: str,
) -> None:
    if row.state not in _RECONCILABLE:
        raise NoOpenPullRequest(check_id)
    now = datetime.now(UTC)
    if row.kind == RemediationKind.config_pr.value:
        if row.pr_number is None:
            raise NoOpenPullRequest(check_id)
        try:
            status = await asyncio.wait_for(
                provider.pull_request_status(connection, repo, row.pr_number),
                timeout=PR_READ_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - provider outage boundary
            log.warning(
                "remediation.reconcile_pr_unavailable",
                connection=connection.id,
                repo=repo.id,
                check=check_id,
                error_type=type(exc).__name__,
            )
            refused = isinstance(exc, ProviderCredentialRejected)
            if refused:
                # The provider refused the credential itself: record it on the connection the
                # way the poller does (#210). A rate limit or outage says nothing about it.
                await record_read_verdict(
                    connection, rejected=True, detected_by="remediation check"
                )
            # Nothing recorded earlier changes: not the state, not the evidence.
            row.reconcile_error = "provider_unavailable"
            row.updated_at = now
            await session.commit()
            await record(
                AuditOutcome.provider_unavailable,
                f"Could not read PR #{row.pr_number} from the provider"
                + (": it refused this connection's credential" if refused else "")
                + "; nothing changed",
            )
            return
        # The provider answered with this credential: it accepts it (#210).
        await record_read_verdict(connection, rejected=False, detected_by="remediation check")
        was_merged = row.pr_state == PrState.merged.value
        row.pr_state = status.state.value
        row.pr_checked_at = now
        row.reconcile_error = None
        row.updated_at = now
        if status.state is PrState.open:
            row.state = RemediationState.pr_open.value
            await session.commit()
            await record(AuditOutcome.pr_open, f"PR #{row.pr_number} is still open")
            return
        if status.state is PrState.closed:
            row.state = RemediationState.pr_closed.value
            row.verification = None
            await session.commit()
            await record(AuditOutcome.pr_closed, f"PR #{row.pr_number} was closed without merging")
            return
        # Merged: record the provider's evidence; it is NOT a verification.
        row.merged_at = status.merged_at
        row.merge_commit_sha = status.merge_commit_sha
        if row.state not in (RemediationState.merged.value, RemediationState.verified.value):
            row.state = RemediationState.merged.value
        await session.commit()
        if not was_merged:
            sha = f" as {status.merge_commit_sha[:7]}" if status.merge_commit_sha else ""
            when = f" at {status.merged_at.isoformat()}" if status.merged_at else ""
            await record(AuditOutcome.pr_merged, f"PR #{row.pr_number} merged{sha}{when}")
        # No merge time from the provider: nothing to compare against, so read afresh.
        evidence_at: datetime | None = _aware(row.merged_at)
    else:
        # A settings write converted from a pre-spec-009 "fixed" row has no recorded time:
        # with nothing to compare a snapshot against, it is always verified by a fresh read.
        evidence_at = _aware(row.applied_at)
    await _verify(session, row, record, connection, provider, repo, check_id, evidence_at)


def _demote_if_verified(row: RemediationRow) -> None:
    """``verified`` means the LATEST verification passed. When a later one does not (or cannot
    be made), the record goes back to its evidence state — merged or applied."""
    if row.state == RemediationState.verified.value:
        row.state = (
            RemediationState.applied.value
            if row.kind == RemediationKind.settings_patch.value
            else RemediationState.merged.value
        )


async def _verify(
    session: AsyncSession,
    row: RemediationRow,
    record: _Recorder,
    connection: ProviderConnection,
    provider: RepoProvider,
    repo: Repo,
    check_id: str,
    evidence_at: datetime | None,
) -> None:
    """Evaluate the check from a snapshot read AFTER the evidence; one bounded read if needed."""
    evaluated_at = _aware(repo.last_evaluated_at)
    snapshot: Repo | None = repo
    refused = False
    if not (
        evaluated_at is not None
        and evidence_at is not None
        and evaluated_at > evidence_at
        and repo.evaluated is not None
        and check_id in repo.evaluated
    ):
        try:
            snapshot = await fresh_read(
                session, provider, connection, repo.id, repo, purpose="remediation check"
            )
        except FreshReadError as err:
            log.warning(
                "remediation.verification_unavailable",
                connection=connection.id,
                repo=repo.id,
                check=check_id,
                reason=err.code,
            )
            snapshot = None
            refused = err.code == "credential_rejected"
    now = datetime.now(UTC)
    if snapshot is None:
        row.verification = VerificationStatus.unavailable.value
        row.reconcile_error = "verification_unavailable"
        row.updated_at = now
        _demote_if_verified(row)
        await session.commit()
        await record(
            AuditOutcome.verification_unavailable,
            (
                "Could not read the repository afresh: the provider refused this connection's "
                "credential; the check was not verified"
                if refused
                else "Could not read the repository afresh; the check was not verified"
            ),
        )
        return
    det, _reason = determination(snapshot, check_id, None)  # no overlay: only the read counts
    verdict = _VERDICT.get(det, VerificationStatus.unknown)
    row.verification = verdict.value
    row.verified_at = snapshot.last_evaluated_at
    row.verified_revision = snapshot.observed_revision
    row.reconcile_error = None
    row.updated_at = now
    at = f" at {snapshot.observed_revision[:7]}" if snapshot.observed_revision else ""
    if verdict is VerificationStatus.verified_pass:
        row.state = RemediationState.verified.value
        await session.commit()
        await record(AuditOutcome.verified, f"Verified: a fresh read passes{at}")
        return
    # It passed before and no longer does: back to evidence-only, never a pass.
    _demote_if_verified(row)
    await session.commit()
    await record(
        AuditOutcome.not_verified,
        f"Not verified: a fresh read{at} shows {verdict.value.replace('_', ' ')}",
    )
