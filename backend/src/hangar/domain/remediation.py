"""Remediation orchestration (FR-010–FR-018; spec 009 verified remediation).

This is the human-triggered correction engine. It resolves the effective tier per the
connection's granted capabilities (FR-010), collapses write tiers to deep-link on read-only
connections (FR-018), and delivers content corrections only as pull requests from a review
branch (FR-014). It performs no autonomous mutation — every call originates from an operator
request (FR-017, AS-8).

What it never does (spec 009, Constitution VIII): turn a click or a successful write request
into a pass. A live correction is recorded as an in-flight PR (``pr_open``) or as an applied
settings change (``applied``); only a later fresh provider evaluation, made by
:mod:`hangar.services.remediation_reconcile`, can verify it. A demo connection's outcomes are
simulated by the offline provider and labelled ``simulated`` everywhere.

Every attempt is audited with the actor and a structured outcome — including failures (#203)
— except an idempotent re-click that reuses an open PR, which changes nothing (FR-015).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from hangar.domain.checks import CATALOG
from hangar.domain.models import (
    AuditOutcome,
    Capability,
    ProviderConnection,
    RemediationKind,
    RemediationState,
    Repo,
    kind_for_tier,
)
from hangar.logging_redaction import redact_detail
from hangar.persistence import repositories as repo_store
from hangar.providers.base import (
    ContentUnsafe,
    CorrectionPlan,
    CorrectionRequest,
    ProviderCredentialRejected,
    RepoProvider,
    provider_name,
)
from hangar.services import audit

SIMULATED = "simulated — demo connection"


class ReadOnlyCollapse(Exception):  # noqa: N818 - a routing outcome, not a programming error
    """Raised when a write correction is requested on a connection lacking write scope.

    Carries the deep-link the caller should surface instead (FR-018 → API 403).
    """

    def __init__(self, deep_link_url: str) -> None:
        super().__init__("connection lacks write scope; collapsed to deep-link")
        self.deep_link_url = deep_link_url


class NoOpenPullRequest(Exception):  # noqa: N818 - kept for API compatibility
    """Raised when there is nothing recorded to reconcile for a check (API 409).

    Prevents fabricating merge evidence or an audit entry for a PR that never existed.
    """

    def __init__(self, check_id: str) -> None:
        super().__init__(f"no Hangar remediation to reconcile for check '{check_id}'")
        self.check_id = check_id


class PlanChanged(Exception):  # noqa: N818 - a refusal, not a programming error
    """The change the operator consented to is no longer what would be written (API 409)."""

    def __init__(self, plan: CorrectionPlan) -> None:
        super().__init__(
            "The proposed change is different from the one you reviewed (the repository "
            "changed since the preview). Review the new preview before applying."
        )
        self.plan = plan


class CorrectionFailed(Exception):  # noqa: N818 - carries the audited failure to the API
    """The provider refused or failed the correction; the failure is already audited.

    ``credential_rejected``: the provider refused the connection's credential itself (#256);
    the connection is already marked ``rejected`` (unless the credential was replaced while
    the write was in flight) and nothing is reported as written."""

    def __init__(
        self,
        message: str,
        *,
        audit_id: int | None,
        unsafe: bool = False,
        credential_rejected: bool = False,
    ) -> None:
        super().__init__(message)
        self.audit_id = audit_id
        self.unsafe = unsafe
        self.credential_rejected = credential_rejected


# What a remediation preview or write that the provider refused for the credential reports:
# no status code, no provider body (#256).
CREDENTIAL_REJECTED_REASON = (
    "the provider refused this connection's credential (expired, revoked or uninstalled); "
    "replace the credential or reconnect, then try again"
)
# The kinds whose preview and write call the provider; a deep link and a report do not, so
# they say nothing about the credential.
_PROVIDER_KINDS = frozenset({RemediationKind.settings_patch, RemediationKind.config_pr})


async def _record_credential(
    connection: ProviderConnection, *, rejected: bool, detected_by: str
) -> None:
    """Record the provider's verdict on the credential a preview or write used (#256).

    The same helper, race guard and ``system`` audit entry as the reads (#210): see
    :func:`hangar.services.connections.record_read_verdict`. A demo connection has no
    credential and records nothing."""
    from hangar.services.connections import record_read_verdict

    await record_read_verdict(connection, rejected=rejected, detected_by=detected_by)


@dataclass(slots=True)
class RemediationOutcome:
    state: RemediationState | None
    pr_url: str | None
    idempotent_hit: bool
    audit_id: int | None
    result_text: str
    outcome: AuditOutcome | None = None
    simulated: bool = False
    readback: dict[str, bool | None] | None = None
    partial: bool = False
    audit_ids: list[int] = field(default_factory=list)


def resolve_kind(check_id: str, connection: ProviderConnection) -> RemediationKind:
    """Map a check's effective tier (given the connection) to a remediation kind."""
    check = CATALOG[check_id]
    return kind_for_tier(check.tier_for(connection.granted_capabilities))


def _short(exc: BaseException) -> str:
    """A bounded, credential-free description of a provider failure for the audit row."""
    if isinstance(exc, (ContentUnsafe, ValueError, LookupError)):
        return str(exc)[:180]
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return (type(exc).__name__ + (f" (HTTP {status})" if status else ""))[:180]


_READBACK_LABELS = {
    "dependabot_alerts": "Dependabot alerts",
    "dependabot_security_updates": "Dependabot security updates",
    "private_vulnerability_reporting": "Private vulnerability reporting",
}


def readback_text(readback: dict[str, bool | None]) -> str:
    words = {True: "on", False: "off", None: "unreadable"}
    return ", ".join(f"{_READBACK_LABELS.get(k, k)} {words[v]}" for k, v in readback.items())


class RemediationService:
    def __init__(self, provider: RepoProvider) -> None:
        self.provider = provider

    async def _request(
        self, session: AsyncSession, repo: Repo, check_id: str, kind: RemediationKind
    ) -> CorrectionRequest:
        policy = await repo_store.get_policy(session)
        return CorrectionRequest(
            repo=repo,
            check_id=check_id,
            check_label=CATALOG[check_id].label,
            kind=kind,
            target=policy.target(check_id),
        )

    async def preview(
        self,
        session: AsyncSession,
        *,
        connection: ProviderConnection,
        repo: Repo,
        check_id: str,
        kind: RemediationKind,
    ) -> CorrectionPlan:
        """The exact change a correction would make (spec 009 FR-006). Writes nothing.

        A write kind on a read-only connection previews the deep-link it collapses to.
        """
        if kind in (RemediationKind.settings_patch, RemediationKind.config_pr) and not (
            connection.writes
        ):
            kind = RemediationKind.deep_link
        request = await self._request(session, repo, check_id, kind)
        try:
            plan = await self.provider.plan_correction(connection, request)
        except ProviderCredentialRejected:
            await _record_credential(connection, rejected=True, detected_by="remediation preview")
            raise
        if kind in _PROVIDER_KINDS:
            # The provider answered reads made with this credential: it accepts it (#256).
            await _record_credential(connection, rejected=False, detected_by="remediation preview")
        plan.simulated = plan.simulated or connection.is_demo
        return plan

    async def _audit(
        self,
        session: AsyncSession,
        *,
        actor: str,
        connection: ProviderConnection,
        repo: Repo,
        check_id: str,
        result: str,
        outcome: AuditOutcome,
        pr_url: str | None = None,
    ) -> int | None:
        entry = await audit.record_correction(
            session,
            actor=actor,
            connection_label=connection.label,
            repo_id=repo.id,
            check_label=CATALOG[check_id].label,
            # A provider error may echo a secret: redact before it is stored (spec 011).
            result=redact_detail(result, limit=256),
            pr_url=pr_url,
            check_id=check_id,
            outcome=outcome,
        )
        return entry.id

    async def remediate(
        self,
        session: AsyncSession,
        *,
        connection: ProviderConnection,
        repo: Repo,
        check_id: str,
        kind: RemediationKind,
        actor: str,
        plan_digest: str | None = None,
    ) -> RemediationOutcome:
        writable = connection.writes
        is_write_kind = kind in (RemediationKind.settings_patch, RemediationKind.config_pr)
        simulated = connection.is_demo
        name = provider_name(connection.provider_type)

        # Read-only collapse (FR-018): a write request on a read-only connection becomes
        # a deep-link; never silently a no-op.
        if is_write_kind and not writable:
            deep = self.provider.deep_link(connection, repo, check_id)
            await self._audit(
                session,
                actor=actor,
                connection=connection,
                repo=repo,
                check_id=check_id,
                result=f"Opened in {name}",
                outcome=AuditOutcome.deep_link,
                pr_url=deep,
            )
            raise ReadOnlyCollapse(deep)

        # Demo idempotency is local (the simulator has no PRs to list). A LIVE connection
        # always asks the provider, which finds an open PR itself — so a PR closed on the
        # provider is never reported as "already open" from a stale local record.
        if kind is RemediationKind.config_pr and simulated:
            existing = await repo_store.get_remediation(session, connection.id, repo.id, check_id)
            if existing is not None and existing.state == RemediationState.pr_open.value:
                return RemediationOutcome(
                    state=RemediationState.pr_open,
                    pr_url=existing.pr_url,
                    idempotent_hit=True,
                    audit_id=None,
                    simulated=True,
                    result_text=f"PR #{existing.pr_number} already open",
                )

        request = await self._request(session, repo, check_id, kind)
        try:
            if plan_digest is not None and is_write_kind:
                plan = await self.provider.plan_correction(connection, request)
                if plan.digest != plan_digest:
                    raise PlanChanged(plan)
                request.plan = plan
            # Apply via the provider. Settings converge; content opens a PR (never a push).
            result = await self.provider.correct(connection, request)
        except PlanChanged:
            # The re-plan was read with this credential: the provider accepts it (#256).
            await _record_credential(connection, rejected=False, detected_by="remediation write")
            raise
        except Exception as exc:  # noqa: BLE001 - every failed attempt is audited (#203)
            refused = isinstance(exc, ProviderCredentialRejected)
            if refused:
                # The provider refused the credential itself: record it on the connection the
                # way the poller and the remediation check do (#256), then audit the attempt.
                await _record_credential(connection, rejected=True, detected_by="remediation write")
            reason = CREDENTIAL_REJECTED_REASON if refused else _short(exc)
            audit_id = await self._audit(
                session,
                actor=actor,
                connection=connection,
                repo=repo,
                check_id=check_id,
                result=f"Failed: {reason}",
                outcome=AuditOutcome.failed,
            )
            raise CorrectionFailed(
                reason,
                audit_id=audit_id,
                unsafe=isinstance(exc, ContentUnsafe),
                credential_rejected=refused,
            ) from exc
        if is_write_kind:
            # The provider accepted a write made with this credential (#256).
            await _record_credential(connection, rejected=False, detected_by="remediation write")

        sim = f" ({SIMULATED})" if simulated else ""

        if kind is RemediationKind.deep_link:
            audit_id = await self._audit(
                session,
                actor=actor,
                connection=connection,
                repo=repo,
                check_id=check_id,
                result=f"Opened in {name}",
                outcome=AuditOutcome.deep_link,
                pr_url=result.deep_link_url,
            )
            return RemediationOutcome(
                state=RemediationState.deep_link,
                pr_url=result.deep_link_url,
                idempotent_hit=False,
                audit_id=audit_id,
                result_text="Opened in provider",
                outcome=AuditOutcome.deep_link,
                simulated=simulated,
            )

        if kind is RemediationKind.report:
            # A report changes nothing and is never a fix: no state is recorded or returned.
            audit_id = await self._audit(
                session,
                actor=actor,
                connection=connection,
                repo=repo,
                check_id=check_id,
                result="Reported",
                outcome=AuditOutcome.reported,
            )
            return RemediationOutcome(
                state=None,
                pr_url=None,
                idempotent_hit=False,
                audit_id=audit_id,
                result_text="Reported",
                outcome=AuditOutcome.reported,
                simulated=simulated,
            )

        if kind is RemediationKind.config_pr:
            existing = await repo_store.get_remediation(session, connection.id, repo.id, check_id)
            pr_number = result.pr_number
            if pr_number is None and simulated and not result.idempotent_hit:
                # Only the demo simulator numbers its own PRs; a live PR number comes from the
                # provider or not at all (never fabricated).
                pr_number = await repo_store.next_pr_number(session)
            # URL construction is the provider's job (provider-agnostic core, Constitution I).
            pr_url = result.pr_url or self.provider.pr_url(connection, repo, pr_number)
            same_pr = existing is not None and existing.pr_number == pr_number
            await repo_store.upsert_remediation(
                session,
                connection_id=connection.id,
                repo_id=repo.id,
                check_id=check_id,
                kind=kind.value,
                state=RemediationState.pr_open.value,
                pr_url=pr_url,
                pr_number=pr_number,
                idempotency_key=f"{connection.id}::{repo.id}::{check_id}",
                # A different PR is a new correction: earlier evidence does not carry over.
                reset_evidence=not same_pr,
                simulated=simulated,
                branch=result.branch,
            )
            if result.idempotent_hit:
                return RemediationOutcome(
                    state=RemediationState.pr_open,
                    pr_url=pr_url,
                    idempotent_hit=True,
                    audit_id=None,
                    result_text=f"PR #{pr_number} already open",
                    simulated=simulated,
                )
            if simulated:
                outcome, text = AuditOutcome.simulated, f"PR #{pr_number} opened{sim}"
            elif result.reused_branch:
                outcome = AuditOutcome.pr_reused
                text = (
                    f"PR #{pr_number} opened from the existing review branch "
                    f"{result.branch}; its file was kept as found"
                )
            else:
                outcome = AuditOutcome.pr_opened
                text = f"PR #{pr_number} opened from {result.branch}"
            audit_id = await self._audit(
                session,
                actor=actor,
                connection=connection,
                repo=repo,
                check_id=check_id,
                result=text,
                outcome=outcome,
                pr_url=pr_url,
            )
            return RemediationOutcome(
                state=RemediationState.pr_open,
                pr_url=pr_url,
                idempotent_hit=False,
                audit_id=audit_id,
                result_text=f"PR #{pr_number} opened",
                outcome=outcome,
                simulated=simulated,
                audit_ids=[audit_id] if audit_id else [],
            )

        # settings_patch
        if simulated:
            await repo_store.upsert_remediation(
                session,
                connection_id=connection.id,
                repo_id=repo.id,
                check_id=check_id,
                kind=kind.value,
                state=RemediationState.fixed.value,
                reset_evidence=True,
                simulated=True,
            )
            audit_id = await self._audit(
                session,
                actor=actor,
                connection=connection,
                repo=repo,
                check_id=check_id,
                result=f"Settings applied{sim}",
                outcome=AuditOutcome.simulated,
            )
            return RemediationOutcome(
                state=RemediationState.fixed,
                pr_url=None,
                idempotent_hit=False,
                audit_id=audit_id,
                result_text="Settings applied (simulated)",
                outcome=AuditOutcome.simulated,
                simulated=True,
                audit_ids=[audit_id] if audit_id else [],
            )
        # Live: the write was accepted and read back. That is evidence of the setting, not a
        # pass — the state is ``applied`` until a fresh evaluation verifies the check.
        readback = result.readback or {}
        await repo_store.upsert_remediation(
            session,
            connection_id=connection.id,
            repo_id=repo.id,
            check_id=check_id,
            kind=kind.value,
            state=RemediationState.applied.value,
            reset_evidence=True,
            simulated=False,
            applied_at=datetime.now(UTC),
            readback=readback,
        )
        if result.partial:
            outcome = AuditOutcome.partial
            text = f"Partially applied: {result.summary}. Read back: {readback_text(readback)}"
        else:
            outcome = AuditOutcome.settings_applied
            text = f"Settings applied. Read back: {readback_text(readback)}"
        audit_id = await self._audit(
            session,
            actor=actor,
            connection=connection,
            repo=repo,
            check_id=check_id,
            result=text,
            outcome=outcome,
        )
        return RemediationOutcome(
            state=RemediationState.applied,
            pr_url=None,
            idempotent_hit=False,
            audit_id=audit_id,
            result_text=text,
            outcome=outcome,
            readback=readback,
            partial=result.partial,
            audit_ids=[audit_id] if audit_id else [],
        )


# Capability re-export so callers don't reach into models for the common check.
__all__ = [
    "RemediationService",
    "RemediationOutcome",
    "ReadOnlyCollapse",
    "NoOpenPullRequest",
    "PlanChanged",
    "CorrectionFailed",
    "resolve_kind",
    "Capability",
    "SIMULATED",
]
