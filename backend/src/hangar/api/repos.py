"""Repo drill-down + remediation endpoints (Story 3; FR-011–FR-018)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import JSONResponse

from hangar.api.deps import actor_dep, session_dep
from hangar.domain.checks import CATALOG
from hangar.domain.models import (
    AuditLogEntry,
    Determination,
    ProviderConnection,
    RemediationKind,
    RemediationState,
    Repo,
    kind_for_tier,
)
from hangar.domain.policy import determination
from hangar.domain.remediation import (
    CorrectionFailed,
    NoOpenPullRequest,
    PlanChanged,
    ReadOnlyCollapse,
    RemediationService,
)
from hangar.persistence import repositories as repo_store
from hangar.persistence.crypto import CredentialEncryptionError, CredentialMissingError
from hangar.providers.base import ContentUnsafe, CorrectionPlan, ProviderCredentialRejected
from hangar.providers.registry import provider_for
from hangar.services.connections import attach_credential
from hangar.services.remediation_reconcile import reconcile
from hangar.services.repo_detail import build_repo_detail, remediation_record
from hangar.services.sync import format_relative

router = APIRouter(tags=["repos"])


@router.get("/repos/{connection_id}/{repo_id}")
async def repo_detail(
    connection_id: str, repo_id: str, session: AsyncSession = Depends(session_dep)
) -> dict:
    repo = await repo_store.get_repo(session, repo_id, connection_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="repo not found")
    conn_row = await repo_store.get_connection_row(session, connection_id)
    if conn_row is None:
        raise HTTPException(status_code=404, detail="connection not found")
    connection = conn_row.to_domain()
    # Scoped load: just this connection's policy + this repo's remediation overlay — never
    # the whole fleet/remediation table to render one repo.
    policy = await repo_store.get_policy(session)
    remediations, pr_urls, pr_numbers = await repo_store.remediation_map_and_pr_urls_for_repo(
        session, connection_id, repo_id
    )
    records = {
        r.check_id: r
        for r in await repo_store.remediation_rows_for_repo(session, connection_id, repo_id)
    }
    detail = build_repo_detail(repo, connection, policy, remediations, pr_urls, pr_numbers, records)
    # Changes to the set of checks this repo is scored on (issue #263): install/policy-scope
    # acceptances and toggles, plus this repo's own acceptances — newest first.
    detail["score_history"] = await repo_store.list_score_set_events(
        session, connection_id=connection_id, repo_id=repo_id, limit=20
    )
    return detail


class RemediateBody(BaseModel):
    kind: RemediationKind
    # The digest of the preview the operator reviewed (spec 009 FR-006). When present, the
    # server recomputes the plan and refuses with 409 plan_changed if it no longer matches.
    plan_digest: str | None = None


async def _load(
    session: AsyncSession, connection_id: str, repo_id: str, check_id: str
) -> tuple[Repo, ProviderConnection]:
    repo = await repo_store.get_repo(session, repo_id, connection_id)
    if repo is None or check_id not in CATALOG:
        raise HTTPException(status_code=404, detail="repo or check not found")
    conn_row = await repo_store.get_connection_row(session, repo.connection_id)
    if conn_row is None:
        raise HTTPException(status_code=404, detail="connection not found")
    connection = conn_row.to_domain()
    # Decrypt and attach the stored credential BEFORE any provider call (fail closed).
    attach_credential(connection, conn_row)
    return repo, connection


def _refuse_not_applicable(repo: Repo, check_id: str) -> None:
    """A check that does not apply to the repository offers no fix (spec 018): refuse before
    any provider call, writing nothing and recording no audit entry."""
    if determination(repo, check_id, None)[0] is Determination.not_applicable:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "not_applicable",
                "message": f"'{check_id}' does not apply to this repository, so there is "
                "nothing to remediate. An operator can override its applicability with a "
                "stated reason.",
            },
        )


def _audit_dict(e: AuditLogEntry) -> dict:
    return {
        # Humanize the entry's REAL timestamp (same as the audit-list endpoint) — never a
        # hardcoded "just now", which would lie if the write lagged.
        "timestamp": format_relative(e.timestamp),
        "repo_id": e.repo_id,
        "check_label": e.check_label,
        "connection_label": e.connection_label,
        "actor": e.actor,
        "result": e.result,
        "pr_url": e.pr_url,
        "check_id": e.check_id,
        "outcome": e.outcome.value if e.outcome else None,
    }


async def _audits(session: AsyncSession, ids: list[int]) -> list[dict]:
    out = []
    for audit_id in ids:
        # Fetch the exact entries this call produced — never "the newest row", which races
        # against concurrent remediations and could echo another correction's audit.
        e = await repo_store.get_audit(session, audit_id)
        if e is not None:
            out.append(_audit_dict(e))
    return out


async def _record_for(
    session: AsyncSession, connection: ProviderConnection, repo_id: str, check_id: str
) -> dict | None:
    row = await repo_store.get_remediation(session, connection.id, repo_id, check_id)
    if row is None:
        return None
    repo = await repo_store.get_repo(session, repo_id, connection.id)
    current = determination(repo, check_id, None)[0] if repo is not None else None
    return remediation_record(row, is_demo=connection.is_demo, current=current)


def _plan_dict(plan: CorrectionPlan) -> dict:
    return {
        "check_id": plan.check_id,
        "kind": plan.kind.value,
        "simulated": plan.simulated,
        "path": plan.path,
        "base_branch": plan.base_branch,
        "base_revision": plan.base_revision,
        "branch": plan.branch,
        "title": plan.title,
        "body": plan.body,
        "existing": plan.existing,
        "content": plan.content,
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
        "plan_digest": plan.digest,
    }


def _kind_for_request(check_id: str, requested: RemediationKind | None) -> RemediationKind:
    """Server-authoritative kind: report/deep-link may be asked for; a write kind is always
    the check's own tier (never trust the client to pick a write the check doesn't have)."""
    if requested in (RemediationKind.report, RemediationKind.deep_link):
        return requested
    return _write_kind_for(check_id)


@router.get("/repos/{connection_id}/{repo_id}/checks/{check_id}/remediation-preview")
async def remediation_preview(
    connection_id: str,
    repo_id: str,
    check_id: str,
    kind: RemediationKind | None = None,
    session: AsyncSession = Depends(session_dep),
) -> dict:
    """The exact change a correction would make, and its side effects (spec 009 FR-006).

    An explicit operator action (not a page read): it reads the current file or settings
    from the provider. It writes nothing and records nothing.
    """
    repo, connection = await _load(session, connection_id, repo_id, check_id)
    _refuse_not_applicable(repo, check_id)
    service = RemediationService(provider_for(connection))
    try:
        plan = await service.preview(
            session,
            connection=connection,
            repo=repo,
            check_id=check_id,
            kind=_kind_for_request(check_id, kind),
        )
    except ContentUnsafe as exc:
        raise HTTPException(
            status_code=409, detail={"code": "content_unsafe", "message": str(exc)}
        ) from exc
    except (CredentialMissingError, CredentialEncryptionError):
        raise
    except ProviderCredentialRejected as exc:
        # Recorded on the connection by the service (#256); the provider's error is not echoed.
        raise HTTPException(
            status_code=502,
            detail={
                "code": "credential_rejected",
                "message": "The provider refused this connection's credential (expired, "
                "revoked or uninstalled), so no change was proposed. Replace the credential "
                "or reconnect.",
            },
        ) from exc
    except Exception as exc:  # noqa: BLE001 - a provider outage is reported, never guessed
        raise HTTPException(
            status_code=502,
            detail={
                "code": "provider_unavailable",
                "message": "The provider could not be read, so no change was proposed.",
            },
        ) from exc
    return _plan_dict(plan)


def _write_kind_for(check_id: str) -> RemediationKind:
    """Resolve the server-authoritative remediation kind from the check's tier.

    Maps every tier (not just patch vs pr) so a link-tier check resolves to a deep-link
    rather than wrongly attempting a config PR.
    """
    return kind_for_tier(CATALOG[check_id].tier)


@router.post("/repos/{connection_id}/{repo_id}/checks/{check_id}/remediate", response_model=None)
async def remediate(
    connection_id: str,
    repo_id: str,
    check_id: str,
    body: RemediateBody,
    session: AsyncSession = Depends(session_dep),
    actor: str = Depends(actor_dep),
) -> dict | JSONResponse:
    repo, connection = await _load(session, connection_id, repo_id, check_id)
    _refuse_not_applicable(repo, check_id)
    kind = _kind_for_request(check_id, body.kind)
    provider = provider_for(connection)
    service = RemediationService(provider)
    try:
        outcome = await service.remediate(
            session,
            connection=connection,
            repo=repo,
            check_id=check_id,
            kind=kind,
            actor=actor,
            plan_digest=body.plan_digest,
        )
    except ReadOnlyCollapse as collapse:
        return JSONResponse(status_code=403, content={"deep_link_url": collapse.deep_link_url})
    except PlanChanged as changed:
        return JSONResponse(
            status_code=409,
            content={
                "detail": {
                    "code": "plan_changed",
                    "message": str(changed),
                    "plan": _plan_dict(changed.plan),
                }
            },
        )
    except CorrectionFailed as failed:
        audits = await _audits(session, [failed.audit_id] if failed.audit_id else [])
        return JSONResponse(
            status_code=409 if failed.unsafe else 502,
            content={
                "detail": {
                    "code": (
                        "content_unsafe"
                        if failed.unsafe
                        else "credential_rejected"
                        if failed.credential_rejected
                        else "correction_failed"
                    ),
                    "message": str(failed),
                    "audit": audits[0] if audits else None,
                }
            },
        )

    audit_ids = list(outcome.audit_ids) or ([outcome.audit_id] if outcome.audit_id else [])
    if outcome.state is RemediationState.applied:
        # A live settings write is evidence, not a pass: verify it now with a fresh read.
        fresh_repo = await repo_store.get_repo(session, repo_id, connection_id) or repo
        result = await reconcile(
            session,
            connection=connection,
            provider=provider,
            repo=fresh_repo,
            check_id=check_id,
            actor=actor,
        )
        audit_ids += result.audit_ids
    audits = await _audits(session, audit_ids)
    record = await _record_for(session, connection, repo_id, check_id)
    return {
        "state": record["state"] if record else (outcome.state.value if outcome.state else None),
        "pr_url": outcome.pr_url,
        "audit": audits[0] if audits else None,
        "audits": audits,
        "idempotent_hit": outcome.idempotent_hit,
        "outcome": outcome.outcome.value if outcome.outcome else None,
        "simulated": outcome.simulated,
        "readback": outcome.readback,
        "partial": outcome.partial,
        "remediation": record,
    }


async def _reconcile(
    session: AsyncSession, connection_id: str, repo_id: str, check_id: str, actor: str
) -> dict:
    repo, connection = await _load(session, connection_id, repo_id, check_id)
    try:
        result = await reconcile(
            session,
            connection=connection,
            provider=provider_for(connection),
            repo=repo,
            check_id=check_id,
            actor=actor,
        )
    except NoOpenPullRequest as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    record = remediation_record(
        result.row, is_demo=connection.is_demo, current=result.determination
    )
    audits = await _audits(session, result.audit_ids)
    return {
        "state": record["state"],
        "pr_url": result.row.pr_url,
        "idempotent_hit": False,
        "remediation": record,
        "determination": result.determination.value,
        "unknown_reason": result.unknown_reason.value if result.unknown_reason else None,
        "audit": audits[0] if audits else None,
        "audits": audits,
    }


@router.post("/repos/{connection_id}/{repo_id}/checks/{check_id}/reconcile")
async def reconcile_remediation(
    connection_id: str,
    repo_id: str,
    check_id: str,
    session: AsyncSession = Depends(session_dep),
    actor: str = Depends(actor_dep),
) -> dict:
    """Check a recorded remediation with the provider (spec 009 "Check with provider").

    Records merge evidence and, after a merge or settings write, a fresh verification —
    separately. Only a fresh passing read verifies; a click never does.
    """
    return await _reconcile(session, connection_id, repo_id, check_id, actor)


@router.post("/repos/{connection_id}/{repo_id}/checks/{check_id}/merge")
async def mark_merged(
    connection_id: str,
    repo_id: str,
    check_id: str,
    session: AsyncSession = Depends(session_dep),
    actor: str = Depends(actor_dep),
) -> dict:
    """Legacy "Mark merged": an alias of reconcile (spec 009). On a live connection it reads
    the PR from the provider; it never records a merge or a pass from the click alone. A demo
    connection simulates the merge, labelled simulated."""
    return await _reconcile(session, connection_id, repo_id, check_id, actor)
