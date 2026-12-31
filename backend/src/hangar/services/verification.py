"""Bounded single-repo re-evaluation for agents (spec 008, ``hangar_verify_fix``).

What it is: one provider read of ONE repository, stored through the same upsert the poller
uses (so the UI shows the same fresh evaluation), and a before/after report for the checks
the agent asked about. What it is not: a connection-wide sync, a retry loop, or a way to turn
a recorded remediation into a pass.

Honest state (Constitution VIII): "after" is computed from the fresh snapshot with NO
remediation overlay. A Hangar-recorded fix, a "mark merged", an open PR or a passing local test
can never yield ``verified_pass`` here — only a fresh provider read that evaluated the check.

Bounds (Constitution VI): one verification in flight per ``(connection, repo)``; a 60 s
cooldown after each one finishes; at most :data:`MAX_CONCURRENT_VERIFICATIONS` in flight across
the whole instance, whoever asks; a 60 s read timeout; no automatic retry; a verification left
pending for 180 s (e.g. the process restarted) is reported as failed. The service token
(``HANGAR_AGENT_SERVICE_TOKEN``, which reaches every connection) also has its own budget,
``HANGAR_AGENT_SERVICE_TOKEN_VERIFY_BUDGET`` (default 10) per
:data:`SERVICE_TOKEN_VERIFY_WINDOW_SECONDS`, and its
verifications cool a repository down only for itself (see :func:`request_verification`).

This module deliberately does not edit ``services/sync.py`` (spec 006 owns it); it composes
the adapter's ``interrogate`` with the existing ``SyncService._upsert_repo``.
"""

from __future__ import annotations

import asyncio
import re
import secrets
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.agent_contract import (
    AgentErrorCode,
    CheckVerdict,
    CheckVerification,
    DeterminationView,
    RevisionCheck,
    RevisionStatus,
    Verification,
    VerifyOutcome,
    VerifyStatus,
)
from hangar.auth.agent_tokens import SERVICE_TOKEN_ID, AgentPrincipal, agent_http_error
from hangar.config import get_settings
from hangar.domain.models import Determination, ProviderConnection, Repo, UnknownReason
from hangar.domain.policy import determination, enabled_checks
from hangar.persistence import repositories as repo_store
from hangar.persistence.models import AgentVerificationRow, ConnectionRow, RepoRow
from hangar.providers.base import ProviderCredentialRejected, RepoProvider
from hangar.services.agent_findings import load_repo_context

log = structlog.get_logger(__name__)

COOLDOWN_SECONDS = 60
READ_TIMEOUT_SECONDS = 60.0
PENDING_TIMEOUT_SECONDS = 180
POLL_AFTER_SECONDS = 5
# Instance-wide: provider reads in flight at once, across every principal and repository. A
# verification is interactive (an agent checking its own fix), so a handful is plenty; it
# bounds what any number of tokens can make Hangar ask a provider for at the same time.
MAX_CONCURRENT_VERIFICATIONS = 4
# The service token's own budget, on top of the per-repo bounds: it reaches every connection,
# so without one a single front end could walk the fleet re-reading one repository after
# another. Ten per ten minutes is one a minute on average — enough for people checking their
# fixes through a front end, far too few to sweep a fleet. Durable (counted from the stored
# rows), so a restart does not refill it. The number is HANGAR_AGENT_SERVICE_TOKEN_VERIFY_BUDGET
# (read per request); behind an authenticating platform it is shared by every user of it.
SERVICE_TOKEN_VERIFY_WINDOW_SECONDS = 600

# Why an expected revision could not be confirmed (issue #222). A revision is confirmed only
# when the fresh read itself reports the default-branch head commit it evaluated.
REVISION_UNCONFIRMED = (
    "The fresh read could not determine the default-branch head commit it evaluated (an empty "
    "repository or an unreadable branch), so the expected revision cannot be confirmed."
)
REVISION_SIMULATED = (
    "This connection's provider (the offline demo simulation) does not report which commit a "
    "read evaluated, so the expected revision cannot be confirmed."
)
REVISION_PENDING = "The verifying read has not completed; nothing has been compared yet."
REVISION_NOT_READ = "The verifying read did not complete, so no revision was observed."
REVISION_NOT_A_COMMIT = (
    "expected_revision is not a commit SHA (7 to 64 hexadecimal characters), so it cannot be "
    "compared with the commit Hangar read."
)
REVISION_MISMATCH = (
    "The fresh read evaluated a different default-branch commit than expected_revision: the "
    "change is not at the head of the default branch (not merged yet, or newer commits landed "
    "since). This read is not evidence about the expected commit."
)

_HEX_RE = re.compile(r"^[0-9a-f]{7,64}$")


def revision_status(expected: str | None, observed: str | None) -> RevisionStatus:
    """Compare the agent's ``expected`` revision with the commit the read ``observed``.

    ``confirmed`` when ``expected`` is the observed commit's SHA or an unambiguous prefix of it
    (7+ hex characters, as git abbreviates); ``mismatch`` when both are known and differ;
    ``unconfirmed`` when either is unknown or ``expected`` is not a commit SHA.
    """
    if not expected:
        return RevisionStatus.not_requested
    want = expected.strip().lower()
    if not _HEX_RE.match(want) or not observed:
        return RevisionStatus.unconfirmed
    return (
        RevisionStatus.confirmed if observed.lower().startswith(want) else RevisionStatus.mismatch
    )


# Serializes the in-flight/cooldown check and the insert, so two concurrent requests for the
# same repo cannot both start a provider read (process-local; Hangar is one process).
_request_lock = asyncio.Lock()


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _view(det: Determination, reason: UnknownReason | None) -> dict:
    return {"determination": det.value, "unknown_reason": reason.value if reason else None}


async def _expire_if_stuck(session: AsyncSession, row: AgentVerificationRow) -> None:
    requested = _aware(row.requested_at)
    if (
        row.status == VerifyStatus.pending.value
        and requested is not None
        and _now() - requested > timedelta(seconds=PENDING_TIMEOUT_SECONDS)
    ):
        row.status = VerifyStatus.failed.value
        row.error_code = "abandoned"
        row.completed_at = _now()
        await session.commit()


# Failures that never reached the provider (or whose read was abandoned by Hangar itself)
# do not start the per-repo cooldown: retrying them costs the provider nothing.
_COOLDOWN_EXEMPT = frozenset({"abandoned", "credential_unavailable", "repo_gone"})


async def _check_instance_bounds(session: AsyncSession, principal: AgentPrincipal) -> None:
    """Refuse (429) past the instance-wide concurrency cap or the service token's budget."""
    now = _now()
    in_flight = (
        await session.execute(
            select(func.count())
            .select_from(AgentVerificationRow)
            .where(
                AgentVerificationRow.status == VerifyStatus.pending.value,
                AgentVerificationRow.requested_at
                > now - timedelta(seconds=PENDING_TIMEOUT_SECONDS),
            )
        )
    ).scalar_one()
    if in_flight >= MAX_CONCURRENT_VERIFICATIONS:
        raise agent_http_error(
            429,
            AgentErrorCode.rate_limited,
            f"Hangar already has {MAX_CONCURRENT_VERIFICATIONS} verifications in flight; it "
            "bounds how many provider reads run at once.",
            f"Wait {POLL_AFTER_SECONDS} seconds and try again.",
            retry_after_seconds=POLL_AFTER_SECONDS,
        )
    if principal.token_id != SERVICE_TOKEN_ID:
        return
    window_start = now - timedelta(seconds=SERVICE_TOKEN_VERIFY_WINDOW_SECONDS)
    used = (
        await session.execute(
            select(AgentVerificationRow.requested_at, AgentVerificationRow.error_code)
            .where(
                AgentVerificationRow.token_id == SERVICE_TOKEN_ID,
                AgentVerificationRow.requested_at > window_start,
            )
            .order_by(AgentVerificationRow.requested_at)
        )
    ).all()
    # Failures that never reached the provider cost nothing and do not count.
    counted = [_aware(at) or now for at, code in used if code not in _COOLDOWN_EXEMPT]
    budget = get_settings().agent_service_token_verify_budget
    if len(counted) >= budget:
        oldest = counted[-budget]
        wait = max(
            1,
            int(SERVICE_TOKEN_VERIFY_WINDOW_SECONDS - (now - oldest).total_seconds()) + 1,
        )
        raise agent_http_error(
            429,
            AgentErrorCode.rate_limited,
            f"The service token may request {budget} verifications per "
            f"{SERVICE_TOKEN_VERIFY_WINDOW_SECONDS // 60} minutes across all repositories, and "
            "has used them.",
            f"Reuse earlier results or wait {wait} seconds.",
            retry_after_seconds=wait,
        )


async def request_verification(
    session: AsyncSession,
    principal: AgentPrincipal,
    connection_id: str,
    repo_id: str,
    check_ids: list[str],
    expected_revision: str | None,
) -> AgentVerificationRow:
    """Validate, apply the per-repo bounds, record "before", and create a pending row."""
    ctx = await load_repo_context(session, principal, connection_id, repo_id)
    enabled = {c["id"]: c for c in ctx.checks}
    wanted = list(dict.fromkeys(check_ids))
    bad = [c for c in wanted if c not in enabled]
    if bad:
        raise agent_http_error(
            422,
            AgentErrorCode.invalid_check,
            "Not enabled checks in Hangar's policy: " + ", ".join(b[:64] for b in bad[:10]) + ".",
            "Use check_id values returned by hangar_list_findings.",
        )

    async with _request_lock:
        recent = (
            (
                await session.execute(
                    select(AgentVerificationRow)
                    .where(
                        AgentVerificationRow.connection_id == connection_id,
                        AgentVerificationRow.repo_id == repo_id,
                    )
                    .order_by(AgentVerificationRow.requested_at.desc())
                    .limit(10)
                )
            )
            .scalars()
            .all()
        )
        for prior in recent:
            await _expire_if_stuck(session, prior)
            if prior.status == VerifyStatus.pending.value:
                raise agent_http_error(
                    409,
                    AgentErrorCode.verification_in_progress,
                    "A verification of this repository is already running.",
                    "Poll it with hangar_verify_fix(verification_id=…) instead of starting "
                    "another.",
                    verification_id=prior.id if prior.token_id == principal.token_id else None,
                    retry_after_seconds=POLL_AFTER_SECONDS,
                )
        # The per-repo cooldown. A verification by an issued token cools the repository down
        # for everyone, as it always has; one by the service token cools it down only for the
        # service token. So the shared front end can neither keep every repository in cooldown
        # (blocking the agents the operator issued tokens to) nor read one repository more than
        # once a minute itself — at most one extra read a minute, and its own budget caps those.
        # The in-flight check above stays shared: one read of a repository at a time, whoever.
        done = [
            r
            for r in recent
            if r.completed_at is not None
            and r.error_code not in _COOLDOWN_EXEMPT
            and (r.token_id == principal.token_id or r.token_id != SERVICE_TOKEN_ID)
        ]
        if done:
            last = max(done, key=lambda r: _aware(r.completed_at) or _now())
            elapsed = (_now() - (_aware(last.completed_at) or _now())).total_seconds()
            if elapsed < COOLDOWN_SECONDS:
                wait = max(1, int(COOLDOWN_SECONDS - elapsed) + 1)
                raise agent_http_error(
                    429,
                    AgentErrorCode.rate_limited,
                    "This repository was verified moments ago; Hangar bounds how often one "
                    "repository is re-read.",
                    f"Reuse the last result or wait {wait} seconds.",
                    retry_after_seconds=wait,
                    verification_id=last.id if last.token_id == principal.token_id else None,
                )

        await _check_instance_bounds(session, principal)

        before = {
            cid: {
                "determination": enabled[cid]["determination"],
                "unknown_reason": enabled[cid]["unknown_reason"],
            }
            for cid in wanted
        }
        row = AgentVerificationRow(
            id="vf_" + secrets.token_hex(8),
            token_id=principal.token_id,
            connection_id=connection_id,
            repo_id=repo_id,
            check_ids=wanted,
            expected_revision=expected_revision,
            status=VerifyStatus.pending.value,
            before=before,
            fresh_snapshot=False,
            requested_at=_now(),
        )
        session.add(row)
        await session.commit()
    log.info(
        "agent.verification_requested",
        verification=row.id,
        token=principal.token_id,
        connection=connection_id,
        repo=repo_id,
        checks=wanted,
    )
    return row


async def _finish_failed(session: AsyncSession, row: AgentVerificationRow, code: str) -> None:
    row.status = VerifyStatus.failed.value
    row.error_code = code
    row.completed_at = _now()
    await session.commit()
    log.warning(
        "agent.verification_failed",
        verification=row.id,
        reason=code,
        connection=row.connection_id,
        repo=row.repo_id,
        note="cached snapshot left untouched",
    )


class FreshReadError(Exception):
    """The bounded fresh read did not complete; ``code`` is ``timed_out``,
    ``credential_rejected`` (the provider refused the connection's credential itself) or
    ``provider_unavailable``. The cached snapshot is left untouched."""

    def __init__(self, code: str, error_type: str) -> None:
        super().__init__(code)
        self.code = code
        self.error_type = error_type


async def fresh_read(
    session: AsyncSession,
    provider: RepoProvider,
    connection: ProviderConnection,
    repo_id: str,
    previous: Repo | None,
    *,
    purpose: str = "a fresh read",
) -> Repo | None:
    """ONE bounded provider read of one repository, stored through the poller's own upsert.

    Shared by the agent verification (spec 008) and remediation reconciliation (spec 009) so
    both evaluate exactly as the poller does and the UI shows the same evaluation. Returns
    the stored snapshot, or None when the adapter had nothing fresh to report. Raises
    :class:`FreshReadError` on a timeout or provider error (no retry; snapshot untouched).
    The caller attaches the credential and resolves the provider first (fail closed).

    What the provider said about the credential is recorded on the connection exactly as the
    poller records it (#210): a refusal marks it ``rejected``, a read the provider answered
    clears a recorded refusal, and a timeout, rate limit or outage changes nothing.
    ``purpose`` names this read in the audit entry a change of state writes.
    """
    from hangar.persistence.db import get_sessionmaker
    from hangar.services.connections import record_read_verdict
    from hangar.services.sync import SyncService

    try:
        snapshot = await asyncio.wait_for(
            provider.interrogate(connection, repo_id, previous=previous),
            timeout=READ_TIMEOUT_SECONDS,
        )
    except TimeoutError as exc:
        raise FreshReadError("timed_out", type(exc).__name__) from exc
    except ProviderCredentialRejected as exc:
        await record_read_verdict(connection, rejected=True, detected_by=purpose)
        raise FreshReadError("credential_rejected", type(exc).__name__) from exc
    except Exception as exc:  # noqa: BLE001 - provider outage boundary
        raise FreshReadError("provider_unavailable", type(exc).__name__) from exc
    if snapshot is None or snapshot.id != repo_id or snapshot.connection_id != connection.id:
        return None
    await SyncService(get_sessionmaker())._upsert_repo(session, snapshot)
    await session.commit()
    # The provider answered this read with the credential: it accepts it.
    await record_read_verdict(connection, rejected=False, detected_by=purpose)
    fresh_row = await session.get(RepoRow, (repo_id, connection.id))
    if fresh_row is not None:
        return fresh_row.to_domain()  # carries the stored applicability overrides (spec 018)
    # Overrides are Hangar's own, never the provider's: a fresh snapshot keeps the stored ones.
    return snapshot.model_copy(
        update={
            "applicability_overrides": previous.applicability_overrides if previous else {},
            "accepted_checks": previous.accepted_checks if previous else [],
        }
    )


async def run_verification(verification_id: str) -> None:
    """Perform the one bounded provider read for a pending verification. Never raises."""
    from hangar.persistence.crypto import CredentialEncryptionError, CredentialMissingError
    from hangar.persistence.db import get_sessionmaker
    from hangar.providers.registry import provider_for
    from hangar.services.connections import attach_credential

    sessionmaker = get_sessionmaker()
    async with sessionmaker() as session:
        row = await session.get(AgentVerificationRow, verification_id)
        if row is None or row.status != VerifyStatus.pending.value:
            return
        try:
            conn_row = await session.get(ConnectionRow, row.connection_id)
            repo_row = await session.get(RepoRow, (row.repo_id, row.connection_id))
            if conn_row is None or repo_row is None:
                await _finish_failed(session, row, "repo_gone")
                return
            connection = conn_row.to_domain()
            previous = repo_row.to_domain()
            try:
                attach_credential(connection, conn_row)
                provider = provider_for(connection)
            except (CredentialEncryptionError, CredentialMissingError):
                # Fail closed: a live connection without a usable credential is never read
                # anonymously or simulated (spec 003).
                await _finish_failed(session, row, "credential_unavailable")
                return
            try:
                fresh = await fresh_read(
                    session,
                    provider,
                    connection,
                    row.repo_id,
                    previous,
                    purpose="agent verification read",
                )
            except FreshReadError as err:
                log.warning(
                    "agent.verification_provider_error",
                    verification=row.id,
                    error_type=err.error_type,
                )
                await _finish_failed(session, row, err.code)
                return

            if fresh is None:
                # The adapter had nothing fresh to report: nothing can be verified.
                row.status = VerifyStatus.completed.value
                row.outcome = VerifyOutcome.inconclusive.value
                row.error_code = "no_fresh_snapshot"
                row.after = {
                    cid: {**row.before[cid], "verdict": CheckVerdict.unconfirmed.value}
                    for cid in row.check_ids
                }
                row.completed_at = _now()
                await session.commit()
                return

            _record_after(row, fresh, simulated=bool(connection.is_demo))
            await session.commit()
            log.info(
                "agent.verification_completed",
                verification=row.id,
                outcome=row.outcome,
                connection=row.connection_id,
                repo=row.repo_id,
            )
        except Exception as exc:  # noqa: BLE001 - never leave a row pending on a bug
            await session.rollback()
            log.error(
                "agent.verification_error",
                verification=verification_id,
                error_type=type(exc).__name__,
            )
            row = await session.get(AgentVerificationRow, verification_id)
            if row is not None and row.status == VerifyStatus.pending.value:
                await _finish_failed(session, row, "internal_error")


_VERDICT: dict[Determination, CheckVerdict] = {
    Determination.verified_pass: CheckVerdict.verified_pass,
    Determination.fail: CheckVerdict.still_failing,
    Determination.unknown: CheckVerdict.unknown,
    Determination.suppressed: CheckVerdict.suppressed,
    Determination.not_applicable: CheckVerdict.not_applicable,
}


# Verifications started over MCP (spec 016) have no FastAPI BackgroundTasks to ride on: the tool
# result IS the HTTP response. Each read runs as its own task, strongly referenced here until it
# finishes (an unreferenced asyncio task can be garbage-collected mid-flight).
_background: set[asyncio.Task[None]] = set()


def start_background(verification_id: str) -> asyncio.Task[None]:
    """Run :func:`run_verification` after the caller returns, exactly as the REST 202 path does."""
    task = asyncio.get_running_loop().create_task(run_verification(verification_id))
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


def _record_after(row: AgentVerificationRow, fresh: Repo, *, simulated: bool = False) -> None:
    """Fill ``after`` from the fresh snapshot WITHOUT the remediation overlay.

    The revision the read evaluated is recorded (#222) — never one carried over from an older
    snapshot — and compared with ``expected_revision``: a mismatch makes the outcome
    ``inconclusive`` (``revision_mismatch``) whatever the checks say, because the read was not
    of the agent's commit; an unconfirmable revision keeps an all-pass outcome ``inconclusive``
    (``revision_unconfirmed``).
    """
    after: dict[str, dict] = {}
    verdicts: list[CheckVerdict] = []
    for cid in row.check_ids:
        det, reason = determination(fresh, cid, None)  # no overlay: only the read counts
        verdict = _VERDICT.get(det, CheckVerdict.unconfirmed)
        verdicts.append(verdict)
        after[cid] = {**_view(det, reason), "verdict": verdict.value}
    row.observed_revision = None if simulated else fresh.observed_revision
    revision = revision_status(row.expected_revision, row.observed_revision)
    all_pass = all(v is CheckVerdict.verified_pass for v in verdicts)
    if revision is RevisionStatus.mismatch:
        outcome = VerifyOutcome.inconclusive
        row.error_code = "revision_mismatch"
    elif any(v is CheckVerdict.still_failing for v in verdicts):
        outcome = VerifyOutcome.not_verified
    elif all_pass and revision is RevisionStatus.unconfirmed:
        outcome = VerifyOutcome.inconclusive
        row.error_code = "revision_unconfirmed"
    elif all_pass:
        outcome = VerifyOutcome.verified
    else:
        outcome = VerifyOutcome.inconclusive
    row.after = after
    row.outcome = outcome.value
    row.status = VerifyStatus.completed.value
    row.fresh_snapshot = True
    row.evaluated_at = fresh.last_evaluated_at
    row.completed_at = _now()


async def get_verification(
    session: AsyncSession, principal: AgentPrincipal, verification_id: str
) -> AgentVerificationRow:
    row = await session.get(AgentVerificationRow, verification_id[:32])
    # Another token's verification, or one for a repo this token no longer covers, is
    # indistinguishable from a missing one.
    if (
        row is None
        or row.token_id != principal.token_id
        or not principal.allows_repo(row.connection_id, row.repo_id)
    ):
        raise agent_http_error(
            404,
            AgentErrorCode.verification_not_found,
            "No verification with that id belongs to this agent token.",
            "Start one with hangar_verify_fix (without verification_id).",
        )
    await _expire_if_stuck(session, row)
    return row


def _note(cid: str, before: dict, after: dict | None, verdict: CheckVerdict | None) -> str:
    if after is None or verdict is None:
        return "Not read yet."
    was = before.get("determination")
    if verdict is CheckVerdict.verified_pass:
        return "A fresh provider read verified this check on the default branch."
    if verdict is CheckVerdict.still_failing:
        if was in (Determination.remediated.value, Determination.pending.value):
            return (
                "Still failing in a fresh provider read. Hangar's recorded fix or open pull "
                "request is not proof of compliance; the change has not taken effect on "
                "the default branch."
            )
        return "Still failing in a fresh provider read."
    if verdict is CheckVerdict.unknown:
        return (
            "The fresh read could not decide this check ("
            + str(after.get("unknown_reason") or "undeterminable")
            + ")."
        )
    if verdict is CheckVerdict.suppressed:
        return "The repository opts out of this check in .hangar.json; it is not scored."
    if verdict is CheckVerdict.not_applicable:
        return (
            "This check does not apply to the repository (see its applicability evidence); "
            "it is not scored and there is nothing to verify."
        )
    return "No fresh snapshot was available, so this check was not verified."


async def to_contract(session: AsyncSession, row: AgentVerificationRow) -> Verification:
    conn_row = await repo_store.get_connection_row(session, row.connection_id)
    simulated = bool(conn_row.is_demo) if conn_row is not None else False
    status = VerifyStatus(row.status)
    checks = []
    for cid in row.check_ids:
        b = row.before.get(cid, {})
        a = (row.after or {}).get(cid)
        verdict = CheckVerdict(a["verdict"]) if a and a.get("verdict") else None
        checks.append(
            CheckVerification(
                check_id=cid,
                before=DeterminationView(
                    determination=Determination(b.get("determination", "unknown")),
                    unknown_reason=UnknownReason(b["unknown_reason"])
                    if b.get("unknown_reason")
                    else None,
                ),
                after=DeterminationView(
                    determination=Determination(a["determination"]),
                    unknown_reason=UnknownReason(a["unknown_reason"])
                    if a.get("unknown_reason")
                    else None,
                )
                if a
                else None,
                verdict=verdict,
                note=_note(cid, b, a, verdict),
            )
        )

    remaining: list[str] = []
    if row.fresh_snapshot:
        repo = await repo_store.get_repo(session, row.repo_id, row.connection_id)
        policy = await repo_store.get_policy(session)
        if repo is not None:
            remaining = [
                c.id
                for c in enabled_checks(policy)
                if determination(repo, c.id, None)[0] is Determination.fail
            ]

    retry: int | None = None
    if status is VerifyStatus.pending:
        retry = POLL_AFTER_SECONDS
    elif row.completed_at is not None:
        left = COOLDOWN_SECONDS - (_now() - (_aware(row.completed_at) or _now())).total_seconds()
        retry = max(0, int(left) + 1) if left > 0 else 0

    revision = _revision_check(row, status, simulated)

    return Verification(
        verification_id=row.id,
        status=status,
        outcome=VerifyOutcome(row.outcome) if row.outcome else None,
        error_code=row.error_code,
        connection_id=row.connection_id,
        repo_id=row.repo_id,
        check_ids=list(row.check_ids),
        simulated=simulated,
        requested_at=_aware(row.requested_at) or _now(),
        completed_at=_aware(row.completed_at),
        retry_after_seconds=retry,
        fresh_snapshot=bool(row.fresh_snapshot),
        evaluated_at=_aware(row.evaluated_at),
        revision=revision,
        checks=checks,
        remaining_failures=remaining,
        guidance=_guidance(row, status, simulated),
    )


def _revision_check(
    row: AgentVerificationRow, status: VerifyStatus, simulated: bool
) -> RevisionCheck:
    observed = row.observed_revision if row.fresh_snapshot else None
    result = revision_status(row.expected_revision, observed)
    reason: str | None = None
    if result is RevisionStatus.mismatch:
        reason = REVISION_MISMATCH
    elif result is RevisionStatus.unconfirmed:
        want = (row.expected_revision or "").strip().lower()
        if not _HEX_RE.match(want):
            reason = REVISION_NOT_A_COMMIT
        elif status is VerifyStatus.pending:
            reason = REVISION_PENDING
        elif simulated:
            reason = REVISION_SIMULATED
        elif not row.fresh_snapshot:
            reason = REVISION_NOT_READ
        else:
            reason = REVISION_UNCONFIRMED
    return RevisionCheck(
        expected=row.expected_revision, observed=observed, status=result, reason=reason
    )


def _guidance(row: AgentVerificationRow, status: VerifyStatus, simulated: bool) -> str:
    sim = (
        " This is a demo connection: the provider read is simulated, not a real one."
        if simulated
        else ""
    )
    if status is VerifyStatus.pending:
        return (
            f"Hangar is reading this repository now. Poll with verification_id={row.id} "
            f"after {POLL_AFTER_SECONDS} seconds; polling never starts another read." + sim
        )
    if status is VerifyStatus.failed:
        reasons = {
            "provider_unavailable": "The provider could not be read; Hangar kept its last "
            "snapshot. Try again after the cooldown; if it persists, tell the operator.",
            "credential_unavailable": "Hangar has no usable credential for this connection; "
            "the operator must replace it. Nothing was read.",
            "credential_rejected": "The provider refused this connection's credential "
            "(expired, revoked or uninstalled), so nothing was verified; Hangar kept its last "
            "snapshot. Tell the operator to replace the credential or reconnect.",
            "timed_out": "The read did not finish in time; Hangar kept its last snapshot. Try "
            "again after the cooldown.",
            "repo_gone": "The repository or its connection is no longer in Hangar.",
            "abandoned": "Hangar stopped tracking this read before it finished; nothing was "
            "verified. Start a new verification.",
        }
        return (
            reasons.get(
                row.error_code or "",
                "The verification failed; nothing was verified. Try again after the cooldown.",
            )
            + sim
        )
    outcome = VerifyOutcome(row.outcome) if row.outcome else VerifyOutcome.inconclusive
    if outcome is VerifyOutcome.verified:
        return (
            "Every requested check holds a verified pass from a fresh read. Call "
            "hangar_list_findings for any remaining work." + sim
        )
    if outcome is VerifyOutcome.not_verified:
        return (
            "At least one requested check still fails in a fresh read. Check that the "
            "change is merged into the default branch, fix it, and verify again after the "
            "cooldown." + sim
        )
    if row.error_code == "revision_mismatch":
        return (
            "The fresh read evaluated a different commit than expected_revision, so it says "
            "nothing about your change. Check that it is merged into the default branch; if "
            "newer commits landed since, verify again with expected_revision set to the "
            "current head (revision.observed) or without it." + sim
        )
    if row.error_code == "revision_unconfirmed":
        return (
            "The fresh read passes, but Hangar cannot confirm it evaluated the expected "
            "revision. Verify again without expected_revision to accept the current "
            "default branch." + sim
        )
    if row.error_code == "no_fresh_snapshot":
        return (
            "The provider returned no fresh snapshot, so nothing was verified. Try again "
            "after the cooldown." + sim
        )
    return "The fresh read could not decide every requested check; see each check's note." + sim
