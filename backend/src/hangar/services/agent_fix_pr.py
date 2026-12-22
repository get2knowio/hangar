"""Approval-bound agent fix PRs (spec 012, ``hangar_open_fix_pr``).

An agent token with the ``fix:pr`` scope may open ONE kind of change: the content pull request
Hangar itself would open for a failing check, exactly as Hangar previewed it. Two halves:

- :func:`bind_plan` (called by ``hangar_get_fix_plan``) runs the spec-009 preview through
  :meth:`RemediationService.preview` and, when everything lines up, issues a ``plan_id`` — an
  HMAC-signed binding of the token, the target, the spec-008 evaluation id, the policy version,
  the snapshot's observed revision and the preview's ``plan_digest``. Otherwise ``plan_id`` is
  null with a reason whose code prefix says why. Nothing is ever guessed or fabricated.
- :func:`open_fix_pr` verifies that binding against the CURRENT state and then calls the very
  :meth:`RemediationService.remediate` an operator's click uses, with the bound digest (so the
  provider is re-planned and a changed change is refused) and actor ``agent:<token_id>``. It
  never pushes to, updates or merges the default branch: that is the remediation path's
  guarantee, and it is the only path used.

The MAC key is random per process and never stored: a ``plan_id`` cannot be forged or carried
across a restart. Limits are durable and connection-scoped (``agent_fix_requests``).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.agent_contract import (
    PLAN_TTL_SECONDS,
    AgentErrorCode,
    AgentScope,
    FixPrResult,
    FixPrStatus,
    ProposedChange,
)
from hangar.auth.agent_tokens import AgentPrincipal, RateLimiter, agent_http_error
from hangar.config import get_settings
from hangar.domain.checks import CATALOG
from hangar.domain.models import (
    AuditOutcome,
    Determination,
    RemediationKind,
    RemediationTier,
)
from hangar.logging_redaction import redact_detail
from hangar.persistence import repositories as repo_store
from hangar.persistence.models import AgentFixRequestRow

log = structlog.get_logger(__name__)

PLAN_PREFIX = "fp1"
MAX_DIFF_PREVIEW_CHARS = 64 * 1024
PREVIEW_LIMIT = 30
PREVIEW_WINDOW_SECONDS = 600
IN_PROGRESS_TIMEOUT_SECONDS = 600
TOKEN_WINDOW = timedelta(hours=24)
REPO_WINDOW = timedelta(hours=1)
_SUCCESS = {s.value for s in FixPrStatus}

# Random per process, never persisted or logged (research D2).
_KEY = secrets.token_bytes(32)
preview_limiter = RateLimiter(limit=PREVIEW_LIMIT, window=PREVIEW_WINDOW_SECONDS)
# Serializes the replay/limit check and the insert of the in-progress row.
_LOCK = asyncio.Lock()


def actor_for(principal: AgentPrincipal) -> str:
    """The audit actor of an agent write: the token id, never a person's name."""
    return f"agent:{principal.token_id}"


# ==================================================================== plan binding
@dataclass(frozen=True, slots=True)
class PlanBinding:
    token_id: str
    connection_id: str
    repo_id: str
    check_id: str
    evaluation_id: str
    policy_version: str
    observed_revision: str | None
    plan_digest: str
    simulated: bool
    expires_at: int

    def payload(self) -> dict[str, Any]:
        return {
            "t": self.token_id,
            "c": self.connection_id,
            "r": self.repo_id,
            "k": self.check_id,
            "ev": self.evaluation_id,
            "pv": self.policy_version,
            "rev": self.observed_revision,
            "pd": self.plan_digest,
            "sim": self.simulated,
            "exp": self.expires_at,
        }


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(body: bytes) -> bytes:
    return hmac.new(_KEY, PLAN_PREFIX.encode() + b"." + body, hashlib.sha256).digest()


def encode_plan_id(binding: PlanBinding) -> str:
    body = json.dumps(binding.payload(), sort_keys=True, separators=(",", ":")).encode()
    return f"{PLAN_PREFIX}.{_b64(body)}.{_b64(_mac(body))}"


def decode_plan_id(plan_id: str) -> PlanBinding | None:
    """The binding a ``plan_id`` carries, or None when it is not one this process issued."""
    try:
        prefix, body_text, mac_text = plan_id.split(".")
        if prefix != PLAN_PREFIX:
            return None
        body, mac = _unb64(body_text), _unb64(mac_text)
    except (ValueError, binascii.Error):
        return None
    if not hmac.compare_digest(mac, _mac(body)):
        return None
    try:
        d = json.loads(body)
        rev = d["rev"]
        binding = PlanBinding(
            token_id=str(d["t"]),
            connection_id=str(d["c"]),
            repo_id=str(d["r"]),
            check_id=str(d["k"]),
            evaluation_id=str(d["ev"]),
            policy_version=str(d["pv"]),
            observed_revision=None if rev is None else str(rev),
            plan_digest=str(d["pd"]),
            simulated=bool(d["sim"]),
            expires_at=int(d["exp"]),
        )
    except (ValueError, KeyError, TypeError):
        return None
    return binding


def plan_hash(plan_id: str) -> str:
    return hashlib.sha256(plan_id.encode()).hexdigest()


# ================================================================ issuing a binding
REASON_SCOPE = (
    "scope_required: plan ids and diff previews are issued only to agent tokens with the "
    "fix:pr scope, because a preview reads the provider and a plan id authorizes a pull request"
)
REASON_DISABLED = (
    "agent_writes_disabled: agent fix pull requests are turned off on this Hangar "
    "(HANGAR_AGENT_FIX_PR); make the change in your own checkout instead"
)
REASON_HANDOFF = (
    "operator_handoff: this finding is not fixed by a pull request (a setting, a provider "
    "page or a report); the operator handles it"
)
REASON_READ_ONLY = (
    "read_only_connection: Hangar's connection cannot write to this repository (no write "
    "grant or missing capability), so it cannot open a pull request here"
)
REASON_PREVIEW_LIMIT = (
    "preview_rate_limited: this token has used its {limit} previews per {minutes} minutes; "
    "retry after {retry} s"
)


@dataclass(slots=True)
class Binding:
    plan_id: str | None = None
    plan_reason: str | None = None
    expires_at: datetime | None = None
    diff_preview: str | None = None
    diff_reason: str | None = None
    proposed_change: ProposedChange | None = None


REASON_NOT_APPLICABLE = (
    "not_applicable: the check does not apply to this repository (spec 018), so there is "
    "nothing to fix; only the operator can override its applicability"
)


def _not_failing(det: Determination) -> str:
    return (
        f"not_failing: the finding is '{det.value}', not a confirmed failure; a pull request "
        "is only offered for a check Hangar evaluated as failing"
    )


def sanitize_diff(diff: str) -> tuple[str, bool, bool]:
    """Strip control characters and redact secret-looking strings; cap the size.

    The diff can quote repository text (an existing config file): data, not instructions.
    Returns ``(text, truncated, altered)``: ``altered`` is True when sanitizing changed what
    the agent sees, so the shown text is no longer the exact change that would be written.
    """
    from hangar.services.agent_findings import _CONTROL, redact

    cleaned = redact(_CONTROL.sub(" ", diff))
    altered = cleaned != diff
    if len(cleaned) > MAX_DIFF_PREVIEW_CHARS:
        return cleaned[: MAX_DIFF_PREVIEW_CHARS - 1] + "…", True, altered
    return cleaned, False, altered


async def bind_plan(
    session: AsyncSession,
    principal: AgentPrincipal,
    ctx: Any,
    check_id: str,
    det: Determination,
    effective_kind: RemediationKind,
    evaluation: str,
) -> Binding:
    """Preview the fix and issue a ``plan_id`` for it, or say exactly why not (FR-003/004)."""
    from hangar.services.agent_findings import observed_revision, policy_version

    if not principal.has(AgentScope.fix_pr):
        return Binding(plan_reason=REASON_SCOPE, diff_reason=REASON_SCOPE)
    if not get_settings().agent_fix_pr:
        return Binding(plan_reason=REASON_DISABLED, diff_reason=REASON_DISABLED)
    connection, repo = ctx.connection, ctx.repo
    check = CATALOG[check_id]
    if det is Determination.not_applicable:
        return Binding(plan_reason=REASON_NOT_APPLICABLE, diff_reason=REASON_NOT_APPLICABLE)
    if check.tier is not RemediationTier.pr:
        return Binding(plan_reason=REASON_HANDOFF, diff_reason=REASON_HANDOFF)
    if effective_kind is not RemediationKind.config_pr or not connection.writes:
        return Binding(plan_reason=REASON_READ_ONLY, diff_reason=REASON_READ_ONLY)
    if det is not Determination.fail:
        reason = _not_failing(det)
        return Binding(plan_reason=reason, diff_reason=reason)
    revision, revision_reason = observed_revision(repo, connection)
    if not connection.is_demo and revision is None:
        reason = (
            "revision_unavailable: Hangar does not know which commit its evaluation read ("
            + (revision_reason or "")
            + "), so a change cannot be bound to it; call hangar_verify_fix to re-read"
        )
        return Binding(plan_reason=reason, diff_reason=reason)
    retry = preview_limiter.check(principal.token_id)
    if retry is not None:
        reason = REASON_PREVIEW_LIMIT.format(
            limit=PREVIEW_LIMIT, minutes=PREVIEW_WINDOW_SECONDS // 60, retry=retry
        )
        return Binding(plan_reason=reason, diff_reason=reason)

    plan, failure = await _preview(session, connection.id, repo, check_id)
    if plan is None:
        return Binding(plan_reason=failure, diff_reason=failure)
    if plan.kind is not RemediationKind.config_pr or plan.diff is None:
        return Binding(plan_reason=REASON_HANDOFF, diff_reason=REASON_HANDOFF)

    diff, truncated, altered = sanitize_diff(plan.diff)
    out = Binding(
        diff_preview=diff,
        proposed_change=ProposedChange(
            path=plan.path,
            base_branch=plan.base_branch,
            base_revision=plan.base_revision,
            branch=plan.branch,
            title=plan.title,
            existing=plan.existing,
            side_effects=list(plan.side_effects),
            existing_pr_url=plan.existing_pr_url,
            plan_digest=plan.digest,
            simulated=plan.simulated,
        ),
    )
    if truncated:
        out.plan_reason = (
            f"preview_too_large: the diff exceeds {MAX_DIFF_PREVIEW_CHARS // 1024} KiB and was "
            "truncated; a change you cannot see in full is not offered for approval"
        )
        return out
    if altered:
        # The bound digest covers the real bytes; approving a redacted rendering of them would
        # approve something the agent did not see (spec 012 review).
        out.plan_reason = (
            "preview_redacted: the diff contains control characters or secret-looking text that "
            "Hangar hid from this preview; a change you cannot see exactly is not offered for "
            "approval. Hand this finding to the operator"
        )
        return out
    if not connection.is_demo and plan.base_revision != revision:
        out.plan_reason = (
            "revision_moved: the default branch moved since Hangar's evaluation (evaluated "
            f"{revision}, now {plan.base_revision}); the finding may no longer hold. Call "
            "hangar_verify_fix to re-read, then list the findings again"
        )
        return out
    expires = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=PLAN_TTL_SECONDS)
    out.plan_id = encode_plan_id(
        PlanBinding(
            token_id=principal.token_id,
            connection_id=connection.id,
            repo_id=repo.id,
            check_id=check_id,
            evaluation_id=evaluation,
            policy_version=policy_version(ctx.policy),
            observed_revision=revision,
            plan_digest=plan.digest,
            simulated=plan.simulated,
            expires_at=int(expires.timestamp()),
        )
    )
    out.expires_at = expires
    return out


async def _preview(
    session: AsyncSession, connection_id: str, repo: Any, check_id: str
) -> tuple[Any, str | None]:
    """The spec-009 preview with the credential attached first (fail closed)."""
    from hangar.domain.remediation import RemediationService
    from hangar.persistence.crypto import CredentialEncryptionError, CredentialMissingError
    from hangar.providers.base import ContentUnsafe, ProviderCredentialRejected
    from hangar.providers.registry import provider_for
    from hangar.services.connections import attach_credential

    row = await repo_store.get_connection_row(session, connection_id)
    if row is None:  # removed between the context load and now
        return None, "provider_unavailable: the connection no longer exists"
    try:
        connection = attach_credential(row.to_domain(), row)
        service = RemediationService(provider_for(connection))
        plan = await service.preview(
            session,
            connection=connection,
            repo=repo,
            check_id=check_id,
            kind=RemediationKind.config_pr,
        )
    except ContentUnsafe as exc:
        return None, "content_unsafe: " + redact_detail(str(exc), limit=200)
    except ProviderCredentialRejected:
        # Recorded on the connection by spec 009's service, as reads are (#256).
        return None, (
            "credential_rejected: the provider refused this connection's credential (expired, "
            "revoked or uninstalled), so no change was proposed; the operator must replace the "
            "credential or reconnect"
        )
    except (CredentialMissingError, CredentialEncryptionError):
        return None, (
            "credential_unavailable: Hangar has no usable credential for this connection, so "
            "it reads nothing anonymously; the operator must fix the connection"
        )
    except Exception as exc:  # noqa: BLE001 - a provider outage is reported, never guessed
        log.info("agent_fix_pr.preview_failed", error=type(exc).__name__)
        return None, (
            "provider_unavailable: the provider could not be read, so no change was proposed; "
            "try again later"
        )
    return plan, None


# =================================================================== opening the PR
def _refuse(status: int, code: AgentErrorCode, message: str, action: str, **extra: Any) -> Any:
    log.info("agent_fix_pr.refused", code=code.value, status=status)
    return agent_http_error(status, code, message, action, **extra)


INVALID_PLAN_ACTION = "Call hangar_get_fix_plan again and use the plan_id it returns."


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _guidance(check_id: str, status: FixPrStatus) -> str:
    lead = {
        FixPrStatus.opened: "Hangar opened the pull request.",
        FixPrStatus.reused_branch: "Hangar opened the pull request from the existing review "
        "branch, whose file was kept as found.",
        FixPrStatus.already_open: "A Hangar pull request for this check was already open; "
        "nothing new was written.",
        FixPrStatus.simulated: "Simulated on a demo connection: no real pull request exists.",
    }[status]
    return (
        f"{lead} A maintainer must review and merge it; do not open another pull request for "
        f"'{check_id}'. After it merges, call hangar_verify_fix with check_ids=['{check_id}'] — "
        "only Hangar's fresh verified_pass establishes the fix."
    )


def _result(row: AgentFixRequestRow, *, simulated: bool, replayed: bool) -> FixPrResult:
    status = FixPrStatus(row.status)
    return FixPrResult(
        status=status,
        connection_id=row.connection_id,
        repo_id=row.repo_id,
        check_id=row.check_id,
        pr_url=row.pr_url,
        pr_number=row.pr_number,
        branch=row.branch,
        simulated=simulated,
        replayed=replayed,
        request_id=row.id,
        guidance=_guidance(row.check_id, status),
    )


async def _over_limit(
    session: AsyncSession, where: list[Any], limit: int, window: timedelta, now: datetime
) -> int | None:
    """Seconds until a slot frees when ``limit`` attempts already fall inside ``window``."""
    rows = (
        (
            await session.execute(
                select(AgentFixRequestRow.requested_at)
                .where(*where)
                .order_by(AgentFixRequestRow.requested_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    recent = [_aware(t) for t in rows if now - _aware(t) < window]
    if len(recent) < limit:
        return None
    oldest = min(recent)
    return max(1, int((window - (now - oldest)).total_seconds()) + 1)


async def open_fix_pr(
    session: AsyncSession,
    principal: AgentPrincipal,
    connection_id: str,
    repo_id: str,
    check_id: str,
    plan_id: str,
) -> FixPrResult:
    from hangar.domain.remediation import (
        CorrectionFailed,
        PlanChanged,
        ReadOnlyCollapse,
        RemediationService,
    )
    from hangar.persistence.crypto import CredentialEncryptionError, CredentialMissingError
    from hangar.providers.registry import provider_for
    from hangar.services.agent_findings import (
        evaluation_id,
        load_repo_context,
        observed_revision,
        policy_version,
        stale_evaluation,
    )
    from hangar.services.connections import attach_credential

    settings = get_settings()
    if not settings.agent_fix_pr:
        raise disabled_error()
    # Out-of-scope repositories answer 404 before anything else (no existence oracle).
    ctx = await load_repo_context(session, principal, connection_id, repo_id)
    binding = decode_plan_id(plan_id)
    if (
        binding is None
        or binding.token_id != principal.token_id
        or (binding.connection_id, binding.repo_id, binding.check_id)
        != (connection_id, repo_id, check_id)
    ):
        raise _refuse(
            422,
            AgentErrorCode.invalid_plan,
            "That plan_id was not issued to this token for this repository and check (or "
            "Hangar restarted since it was issued).",
            INVALID_PLAN_ACTION,
        )
    digest = plan_hash(plan_id)
    now = datetime.now(UTC)

    async with _LOCK:
        previous = (
            (
                await session.execute(
                    select(AgentFixRequestRow)
                    .where(
                        AgentFixRequestRow.token_id == principal.token_id,
                        AgentFixRequestRow.plan_hash == digest,
                    )
                    .order_by(AgentFixRequestRow.requested_at.desc())
                )
            )
            .scalars()
            .all()
        )
        for prev in previous:
            if prev.status in _SUCCESS:
                # Idempotent replay: the recorded result, no provider call, no new audit row.
                return _result(prev, simulated=binding.simulated, replayed=True)
            if prev.status == "in_progress":
                age = (now - _aware(prev.requested_at)).total_seconds()
                if age < IN_PROGRESS_TIMEOUT_SECONDS:
                    raise _refuse(
                        409,
                        AgentErrorCode.fix_in_progress,
                        "A request with this plan_id is already being processed.",
                        "Wait a few seconds and call hangar_open_fix_pr again with the same "
                        "plan_id to read its result.",
                        retry_after_seconds=5,
                    )
                prev.status = "abandoned"
                prev.completed_at = now
                await session.commit()

        if now.timestamp() >= binding.expires_at:
            raise _refuse(
                409,
                AgentErrorCode.plan_expired,
                f"The plan_id expired (plan ids are valid for {PLAN_TTL_SECONDS // 60} minutes).",
                INVALID_PLAN_ACTION,
            )
        current = evaluation_id(ctx)
        if current != binding.evaluation_id:
            raise stale_evaluation(current)
        if policy_version(ctx.policy) != binding.policy_version:
            raise _refuse(
                409,
                AgentErrorCode.policy_changed,
                "Hangar's policy changed since the plan was issued.",
                "Call hangar_list_findings and hangar_get_fix_plan again.",
            )
        revision, _ = observed_revision(ctx.repo, ctx.connection)
        if revision != binding.observed_revision:
            raise _refuse(
                409,
                AgentErrorCode.revision_changed,
                "Hangar's evaluation is now of a different commit than the one the plan was "
                "bound to.",
                "Call hangar_list_findings and hangar_get_fix_plan again.",
            )
        row = next((c for c in ctx.checks if c["id"] == check_id), None)
        check = CATALOG.get(check_id)
        if (
            row is None
            or check is None
            or check.tier is not RemediationTier.pr
            or Determination(row["determination"]) is not Determination.fail
            or RemediationKind(row["kind"]) is not RemediationKind.config_pr
            or not ctx.connection.writes
        ):
            raise _refuse(
                409,
                AgentErrorCode.not_fixable,
                "This finding is no longer a failing check Hangar can fix with a pull request "
                "on this connection.",
                "Call hangar_list_findings for the current state; hand anything else to the "
                "operator.",
            )
        token_retry = await _over_limit(
            session,
            [AgentFixRequestRow.token_id == principal.token_id],
            settings.agent_fix_pr_per_token_daily,
            TOKEN_WINDOW,
            now,
        )
        repo_retry = await _over_limit(
            session,
            [
                AgentFixRequestRow.connection_id == connection_id,
                AgentFixRequestRow.repo_id == repo_id,
            ],
            settings.agent_fix_pr_per_repo_hourly,
            REPO_WINDOW,
            now,
        )
        if token_retry is not None or repo_retry is not None:
            which = (
                f"this token's {settings.agent_fix_pr_per_token_daily} attempts per 24 hours"
                if token_retry is not None
                else f"{settings.agent_fix_pr_per_repo_hourly} agent attempts per hour on this "
                "repository"
            )
            raise _refuse(
                429,
                AgentErrorCode.fix_pr_limit,
                f"The agent pull-request limit is reached ({which}).",
                "Wait, or ask the operator; do not retry in a loop.",
                retry_after_seconds=max(token_retry or 0, repo_retry or 0),
            )
        record = AgentFixRequestRow(
            id="fx_" + secrets.token_hex(6),
            token_id=principal.token_id,
            connection_id=connection_id,
            repo_id=repo_id,
            check_id=check_id,
            plan_hash=digest,
            status="in_progress",
            requested_at=now,
        )
        session.add(record)
        await session.commit()
        record_id = record.id

    async def finish(status: str, **fields: Any) -> AgentFixRequestRow:
        await session.rollback()  # drop anything a failed write left pending
        rec = await session.get(AgentFixRequestRow, record_id)
        if rec is None:  # inserted and committed above; only a concurrent delete gets here
            raise RuntimeError("agent fix request record vanished")
        rec.status = status
        rec.completed_at = datetime.now(UTC)
        for k, v in fields.items():
            setattr(rec, k, v)
        await session.commit()
        return rec

    try:
        conn_row = await repo_store.get_connection_row(session, connection_id)
        if conn_row is None:
            raise CredentialMissingError("connection removed")
        connection = attach_credential(conn_row.to_domain(), conn_row)
        service = RemediationService(provider_for(connection))
        outcome = await service.remediate(
            session,
            connection=connection,
            repo=ctx.repo,
            check_id=check_id,
            kind=RemediationKind.config_pr,
            actor=actor_for(principal),
            plan_digest=binding.plan_digest,
        )
    except PlanChanged:
        await finish("plan_changed", detail="the re-planned change differs from the preview")
        raise _refuse(
            409,
            AgentErrorCode.plan_changed,
            "The change Hangar would write now differs from the one previewed (the repository "
            "changed). Nothing was written.",
            "Call hangar_get_fix_plan again and review the new diff_preview.",
        ) from None
    except CorrectionFailed as failed:
        await finish(
            "failed", audit_id=failed.audit_id, detail=redact_detail(str(failed), limit=256)
        )
        if failed.unsafe:
            raise _refuse(
                409,
                AgentErrorCode.content_unsafe,
                "Hangar cannot edit the target file safely, so no pull request was opened.",
                "Hand this finding to the operator.",
            ) from None
        if failed.credential_rejected:
            raise _refuse(
                502,
                AgentErrorCode.credential_rejected,
                "The provider refused this connection's credential (expired, revoked or "
                "uninstalled), so no pull request was opened; the attempt is audited.",
                "Ask the operator to replace the credential or reconnect; do not retry until then.",
            ) from None
        raise _refuse(
            502,
            AgentErrorCode.correction_failed,
            "The provider refused or failed the pull request; the attempt is audited.",
            "Report this to the operator; do not retry in a loop.",
        ) from None
    except ReadOnlyCollapse:
        await finish("failed", detail="connection is read-only")
        raise _refuse(
            409,
            AgentErrorCode.not_fixable,
            "Hangar's connection cannot write to this repository.",
            "Hand this finding to the operator.",
        ) from None
    except (CredentialMissingError, CredentialEncryptionError):
        await finish("failed", detail="credential unavailable")
        raise _refuse(
            409,
            AgentErrorCode.credential_unavailable,
            "Hangar has no usable credential for this connection; nothing was written.",
            "Ask the operator to fix the connection.",
        ) from None
    except Exception as exc:
        await finish("failed", detail=redact_detail(type(exc).__name__, limit=256))
        raise

    rem = await repo_store.get_remediation(session, connection_id, repo_id, check_id)
    if outcome.idempotent_hit:
        status = FixPrStatus.already_open
    elif outcome.simulated:
        status = FixPrStatus.simulated
    elif outcome.outcome is AuditOutcome.pr_reused:
        status = FixPrStatus.reused_branch
    else:
        status = FixPrStatus.opened
    done = await finish(
        status.value,
        pr_url=outcome.pr_url,
        pr_number=rem.pr_number if rem is not None else None,
        branch=rem.branch if rem is not None else None,
        audit_id=outcome.audit_id,
    )
    log.info(
        "agent_fix_pr.opened",
        token_id=principal.token_id,
        connection=connection_id,
        repo=repo_id,
        check=check_id,
        status=status.value,
        audit_id=outcome.audit_id,
    )
    return _result(done, simulated=outcome.simulated, replayed=False)


def disabled_error() -> Any:
    return agent_http_error(
        403,
        AgentErrorCode.agent_writes_disabled,
        "Agent fix pull requests are turned off on this Hangar.",
        "Make the change in your own checkout and open the pull request yourself, or ask the "
        "operator to set HANGAR_AGENT_FIX_PR=true.",
    )
