"""Data-access helpers over the ORM — keep query logic out of services/API."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from hangar.domain.models import (
    ApplicabilityOverride,
    AuditLogEntry,
    AuditOutcome,
    Policy,
    PolicyEntry,
    ProviderConnection,
    RemediationState,
    Repo,
)
from hangar.domain.policy import FilteredRemediationMap, RemediationMap, default_policy
from hangar.persistence.models import (
    AuditRow,
    ConnectionRow,
    GitHubAppRegistration,
    PolicyRow,
    RemediationRow,
    RepoRow,
    ScoreSetEventRow,
)


# --------------------------------------------------------------- connections
async def list_connections(session: AsyncSession) -> list[ProviderConnection]:
    rows = (await session.execute(select(ConnectionRow))).scalars().all()
    return [r.to_domain() for r in rows]


async def get_connection_row(session: AsyncSession, connection_id: str) -> ConnectionRow | None:
    return await session.get(ConnectionRow, connection_id)


async def delete_connection(session: AsyncSession, connection_id: str) -> None:
    """Drop the connection + its repos (cascade); audit rows are retained (clarification)."""
    await session.execute(delete(RepoRow).where(RepoRow.connection_id == connection_id))
    await session.execute(delete(ConnectionRow).where(ConnectionRow.id == connection_id))
    await session.commit()


# ---------------------------------------------------------------------- repos
async def list_repos(session: AsyncSession, connection_id: str | None = None) -> list[Repo]:
    stmt = select(RepoRow)
    if connection_id and connection_id != "all":
        stmt = stmt.where(RepoRow.connection_id == connection_id)
    rows = (await session.execute(stmt)).scalars().all()
    return [r.to_domain() for r in rows]


async def prune_repos_outside_allowlist(
    session: AsyncSession, connection_id: str, keep: list[str] | None
) -> int:
    """Delete this connection's repo snapshots whose name is not in ``keep``.

    ``None`` means "no allowlist" (watch all) — nothing is pruned; ``[]`` (watch none) prunes
    every repo of the connection. Returns the row count
    removed. Scoped to ``connection_id`` so a same-named repo on another connection is
    never touched (Constitution I)."""
    if keep is None:
        return 0
    result = await session.execute(
        delete(RepoRow).where(
            RepoRow.connection_id == connection_id,
            RepoRow.id.notin_(keep),
        )
    )
    # A de-selected repo is no longer a write target: its connection-scoped remediation
    # overlay goes too, so re-selecting it later never inherits a stale "PR open" state
    # (spec 013 D9 — the authoritative-prune path already did this). Audit rows are kept.
    await session.execute(
        delete(RemediationRow).where(
            RemediationRow.connection_id == connection_id,
            RemediationRow.repo_id.notin_(keep),
        )
    )
    await session.commit()
    # rowcount lives on the CursorResult; Result's static type doesn't expose it.
    return getattr(result, "rowcount", 0) or 0


async def prune_repos_not_listed(
    session: AsyncSession, connection_id: str, listed: set[str]
) -> list[str]:
    """Remove this connection's cached repos absent from an AUTHORITATIVE listing (spec 006
    FR-011). The caller guarantees the listing was complete — never call this on a partial
    one (FR-012). Their connection-scoped remediation overlays go too, so a future repo that
    reuses the name does not inherit a stale "PR open" state; audit entries are kept.
    Returns the pruned names. Commits."""
    names = [
        n
        for (n,) in (
            await session.execute(select(RepoRow.id).where(RepoRow.connection_id == connection_id))
        ).all()
        if n not in listed
    ]
    if names:
        await session.execute(
            delete(RepoRow).where(RepoRow.connection_id == connection_id, RepoRow.id.in_(names))
        )
        await session.execute(
            delete(RemediationRow).where(
                RemediationRow.connection_id == connection_id, RemediationRow.repo_id.in_(names)
            )
        )
        await session.commit()
    return names


async def rename_repos(session: AsyncSession, connection_id: str, renames: dict[str, str]) -> None:
    """Move renamed repos' snapshots and remediation overlays to their new names, within one
    connection (spec 006 FR-011). ``renames`` maps old name → new name for every cached repo
    whose provider id is now listed under another name.

    All moves are applied together, so chains (a→b while b→c) and swaps (a↔b) keep every
    snapshot: each row goes to a temporary name first, then to its final one. A row cached
    under a target name that is NOT itself moving (a deleted repo whose name the rename
    took) is replaced. Commits."""
    if not renames:
        return
    moving = set(renames)
    stale = [new for new in renames.values() if new not in moving]
    if stale:
        await session.execute(
            delete(RepoRow).where(RepoRow.connection_id == connection_id, RepoRow.id.in_(stale))
        )
        await session.execute(
            delete(RemediationRow).where(
                RemediationRow.connection_id == connection_id, RemediationRow.repo_id.in_(stale)
            )
        )
    # "/" never occurs in a repo name, so a temporary name cannot collide with a real one.
    temp = {old: f"hangar-renaming/{i}" for i, old in enumerate(renames)}
    for src, dst in [
        *((old, temp[old]) for old in renames),
        *((temp[old], new) for old, new in renames.items()),
    ]:
        await session.execute(
            update(RepoRow)
            .where(RepoRow.connection_id == connection_id, RepoRow.id == src)
            .values(id=dst)
        )
        await session.execute(
            update(RemediationRow)
            .where(RemediationRow.connection_id == connection_id, RemediationRow.repo_id == src)
            .values(repo_id=dst)
        )
    await session.commit()


async def repo_sync_state(
    session: AsyncSession, connection_id: str
) -> dict[str, tuple[datetime | None, str | None]]:
    """``name → (last_attempt_at, provider_repo_id)`` for one connection's cached repos, in
    one query (fair ordering and rename matching, spec 006)."""
    rows = await session.execute(
        select(RepoRow.id, RepoRow.last_attempt_at, RepoRow.provider_repo_id).where(
            RepoRow.connection_id == connection_id
        )
    )
    return {name: (at, pid) for name, at, pid in rows.all()}


async def repo_freshness_rows(
    session: AsyncSession, connection_id: str | None = None
) -> list[tuple[str, datetime | None, str | None]]:
    """``(connection_id, last_evaluated_at, sync_error)`` for cached repos (all, or one
    connection's) — the inputs to coverage without loading whole snapshots, in one query."""
    stmt = select(RepoRow.connection_id, RepoRow.last_evaluated_at, RepoRow.sync_error)
    if connection_id is not None:
        stmt = stmt.where(RepoRow.connection_id == connection_id)
    rows = await session.execute(stmt)
    return [(cid, at, err) for cid, at, err in rows.all()]


async def repo_counts_by_connection(session: AsyncSession) -> dict[str, int]:
    """Repo count per connection in a single grouped query (avoids N+1 on /providers)."""
    rows = await session.execute(
        select(RepoRow.connection_id, func.count()).group_by(RepoRow.connection_id)
    )
    return {cid: n for cid, n in rows.all()}


async def get_repo(session: AsyncSession, repo_id: str, connection_id: str) -> Repo | None:
    # Always resolved by the composite (id, connection_id) PK — never by id alone, which
    # would silently pick one of several same-named repos across connections (Constitution I).
    row = await session.get(RepoRow, (repo_id, connection_id))
    return row.to_domain() if row else None


# -------------------------------------------------------------------- policy
async def get_policy(session: AsyncSession) -> Policy:
    row = await session.get(PolicyRow, "default")
    if row is None:
        policy = default_policy()
        try:
            await save_policy(session, policy)
            return policy
        except IntegrityError:
            # A concurrent first request created the default row between our read and our
            # insert (seen as a 500 on a fresh install's first page load, spec 005 packaged
            # smoke). The row now exists: read it instead of failing.
            await session.rollback()
            row = await session.get(PolicyRow, "default")
            if row is None:
                raise
    return _policy_from_row(row)


def _policy_from_row(row: PolicyRow) -> Policy:
    # A policy stored before catalog versions existed (NULL) was reviewed against version 1.
    return Policy(
        id=row.id,
        name=row.name,
        entries=[PolicyEntry(**e) for e in (row.entries or [])],
        catalog_version=row.catalog_version if row.catalog_version is not None else 1,
    )


async def get_policy_by_id(session: AsyncSession, policy_id: str) -> Policy | None:
    """A stored policy by id, or None. The default policy is created on first read."""
    if policy_id == "default":
        return await get_policy(session)
    row = await session.get(PolicyRow, policy_id)
    return _policy_from_row(row) if row is not None else None


async def list_policies(session: AsyncSession) -> list[Policy]:
    """Every stored policy (the default one created on first read), default first."""
    default = await get_policy(session)
    rows = (
        (await session.execute(select(PolicyRow).where(PolicyRow.id != "default"))).scalars().all()
    )
    return [default, *(_policy_from_row(r) for r in sorted(rows, key=lambda r: r.id))]


async def save_policy(session: AsyncSession, policy: Policy, *, commit: bool = True) -> None:
    row = await session.get(PolicyRow, policy.id)
    entries = [e.model_dump() for e in policy.entries]
    if row is None:
        session.add(
            PolicyRow(
                id=policy.id,
                name=policy.name,
                entries=entries,
                catalog_version=policy.catalog_version,
            )
        )
    else:
        row.name = policy.name
        row.entries = entries
        row.catalog_version = policy.catalog_version
    if commit:
        await session.commit()


# ------------------------------------------------------- per-repo acceptance (#263)
async def _row_for_update(
    session: AsyncSession, repo_id: str, connection_id: str, column: InstrumentedAttribute[Any]
) -> RepoRow | None:
    """The repo row, locked for this transaction and read fresh — for a read-modify-write of one
    of its JSON maps (``column``), so two concurrent writers never lose each other's keys.

    A no-op UPDATE of ``column`` takes the write lock first: a row lock on Postgres, the
    database's write lock on SQLite (whose plain SELECT takes none and which has no
    ``FOR UPDATE``). A concurrent writer waits for this transaction to commit. The row is then
    re-read (``populate_existing``), never served from the session's identity map, which may
    hold the copy loaded before the lock (review finding 2).
    """
    await session.execute(
        update(RepoRow)
        .where(RepoRow.id == repo_id, RepoRow.connection_id == connection_id)
        .values({column: column})
        .execution_options(synchronize_session=False)
    )
    return await session.get(
        RepoRow, (repo_id, connection_id), populate_existing=True, with_for_update=True
    )


async def set_repo_acceptance(
    session: AsyncSession,
    connection_id: str,
    repo_id: str,
    *,
    accept: list[str],
    withdraw: list[str],
    actor: str,
    at: datetime,
) -> tuple[list[str], list[str]] | None:
    """Add/remove preview-check acceptances on one repo, keyed by (id, connection_id).

    Returns the ids actually added and actually removed (an id already in that state is a
    no-op), or None when the repo is not cached on that connection. Does not commit. The row is
    locked and re-read first, so a concurrent acceptance on the same repo is never lost.
    """
    row = await _row_for_update(session, repo_id, connection_id, RepoRow.accepted_checks)
    if row is None:
        return None
    current: dict = dict(row.accepted_checks or {})
    added = [c for c in accept if c not in current]
    removed = [c for c in withdraw if c in current]
    for cid in added:
        current[cid] = {"by": actor, "at": at.isoformat()}
    for cid in removed:
        current.pop(cid, None)
    if added or removed:
        row.accepted_checks = current or None
    return added, removed


# ------------------------------------------- applicability overrides (spec 018)
async def set_applicability_override(
    session: AsyncSession,
    connection_id: str,
    repo_id: str,
    check_id: str,
    override: ApplicabilityOverride | None,
) -> bool | None:
    """Set (or, with ``None``, clear) one repo's applicability override for one check, keyed by
    (id, connection_id) so a same-named repo on another connection is untouched.

    Returns whether the stored override changed (setting the same decision and reason again,
    or clearing one that is not there, is a no-op), or None when the repo is not cached on that
    connection. Does not commit. Only the override endpoints call this — never sync. The row is
    locked and re-read first, so a concurrent override on another check is never lost.
    """
    row = await _row_for_update(session, repo_id, connection_id, RepoRow.applicability_overrides)
    if row is None:
        return None
    current: dict = dict(row.applicability_overrides or {})
    existing = current.get(check_id)
    if override is None:
        if existing is None:
            return False
        current.pop(check_id)
    else:
        stored = override.model_dump(mode="json")
        if isinstance(existing, dict) and (
            existing.get("decision"),
            existing.get("reason"),
        ) == (stored["decision"], stored["reason"]):
            return False
        current[check_id] = stored
    row.applicability_overrides = current or None
    return True


# ------------------------------------------------------ score-set history (#263)
async def append_score_set_event(session: AsyncSession, event: dict) -> dict:
    """Append one scored-check-set change. Does not commit; returns the stored shape."""
    row = ScoreSetEventRow(**event)
    session.add(row)
    await session.flush()
    return score_set_event_dict(row)


def score_set_event_dict(row: ScoreSetEventRow) -> dict:
    return {
        "id": row.id,
        "timestamp": row.timestamp.isoformat(),
        "actor": row.actor,
        "scope": row.scope,
        "policy_id": row.policy_id,
        "connection_id": row.connection_id,
        "repo_id": row.repo_id,
        "added": list(row.added or []),
        "removed": list(row.removed or []),
        "catalog_version_before": row.catalog_version_before,
        "catalog_version_after": row.catalog_version_after,
        "annotation": row.annotation,
    }


async def list_score_set_events(
    session: AsyncSession,
    *,
    connection_id: str | None = None,
    repo_id: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Newest first. With a repo, the events that changed THAT repo's scored set: its own
    repo-scope events plus every install/policy-scope event (which applies to all repos)."""
    stmt = select(ScoreSetEventRow)
    if connection_id is not None and repo_id is not None:
        stmt = stmt.where(
            (ScoreSetEventRow.repo_id.is_(None))
            | (
                (ScoreSetEventRow.connection_id == connection_id)
                & (ScoreSetEventRow.repo_id == repo_id)
            )
        )
    stmt = stmt.order_by(ScoreSetEventRow.id.desc()).limit(limit)
    rows = (await session.execute(stmt)).scalars().all()
    return [score_set_event_dict(r) for r in rows]


# --------------------------------------------------------------- remediations
def _rem_key(row: RemediationRow) -> tuple[str, str, str]:
    return (row.connection_id, row.repo_id, row.check_id)


# States that may overlay a finding at all (spec 009 D1). ``fixed`` is the demo simulator's
# recorded fix: it overlays ONLY a demo connection's finding. Every other state records
# provider evidence and leaves the snapshot's own determination in charge.
_IN_FLIGHT = frozenset({RemediationState.working, RemediationState.pr_open})


def overlay_state(state: str, *, is_demo: bool) -> RemediationState | None:
    """The overlay a stored remediation state contributes, or None (snapshot decides).

    Defence in depth for Constitution VIII: even if a ``fixed`` row exists on a live connection
    (a legacy row the migration missed, or a future bug), it never becomes a pass here.
    """
    try:
        rem = RemediationState(state)
    except ValueError:
        return None
    if rem in _IN_FLIGHT:
        return rem
    if rem is RemediationState.fixed and is_demo:
        return rem
    return None


def _demo_ids_stmt() -> Select[str]:
    return select(ConnectionRow.id).where(ConnectionRow.is_demo.is_(True))


async def remediation_map(
    session: AsyncSession, connection_id: str | None = None
) -> RemediationMap:
    """State overlay for the fleet. Scope to ``connection_id`` when a single connection is
    selected so an overview/scorecard read doesn't scan the whole RemediationRow table for
    a one-connection view (mirrors ``list_repos``' scoping)."""
    stmt = select(RemediationRow)
    if connection_id and connection_id != "all":
        stmt = stmt.where(RemediationRow.connection_id == connection_id)
    rows = (await session.execute(stmt)).scalars().all()
    demo = set((await session.execute(_demo_ids_stmt())).scalars().all())
    out = FilteredRemediationMap()
    for r in rows:
        rem = overlay_state(r.state, is_demo=r.connection_id in demo)
        if rem is not None:
            out[_rem_key(r)] = rem
    return out


async def remediation_rows_for_repo(
    session: AsyncSession, connection_id: str, repo_id: str
) -> list[RemediationRow]:
    """Every remediation record for ONE repo (the drill-in path) — a scoped query."""
    return list(
        (
            await session.execute(
                select(RemediationRow).where(
                    RemediationRow.connection_id == connection_id,
                    RemediationRow.repo_id == repo_id,
                )
            )
        )
        .scalars()
        .all()
    )


async def remediation_map_and_pr_urls_for_repo(
    session: AsyncSession, connection_id: str, repo_id: str
) -> tuple[
    RemediationMap,
    dict[tuple[str, str, str], str | None],
    dict[tuple[str, str, str], int | None],
]:
    """State map + PR-url + PR-number overlays for ONE repo (the drill-in path) — a scoped
    query rather than scanning the whole RemediationRow table to render a single repo."""
    rows = await remediation_rows_for_repo(session, connection_id, repo_id)
    conn = await session.get(ConnectionRow, connection_id)
    is_demo = bool(conn is not None and conn.is_demo)
    state = FilteredRemediationMap()
    for r in rows:
        rem = overlay_state(r.state, is_demo=is_demo)
        if rem is not None:
            state[_rem_key(r)] = rem
    pr_urls = {_rem_key(r): r.pr_url for r in rows}
    pr_numbers = {_rem_key(r): r.pr_number for r in rows}
    return state, pr_urls, pr_numbers


async def get_remediation(
    session: AsyncSession, connection_id: str, repo_id: str, check_id: str
) -> RemediationRow | None:
    return await session.get(
        RemediationRow,
        {"connection_id": connection_id, "repo_id": repo_id, "check_id": check_id},
    )


# Evidence fields a caller may set alongside the state (spec 009).
_EVIDENCE_FIELDS = frozenset(
    {
        "simulated",
        "branch",
        "pr_state",
        "merged_at",
        "merge_commit_sha",
        "pr_checked_at",
        "applied_at",
        "readback",
        "verification",
        "verified_at",
        "verified_revision",
        "reconcile_error",
    }
)


async def upsert_remediation(
    session: AsyncSession,
    *,
    connection_id: str,
    repo_id: str,
    check_id: str,
    kind: str,
    state: str,
    pr_url: str | None = None,
    pr_number: int | None = None,
    idempotency_key: str | None = None,
    reset_evidence: bool = False,
    **evidence: object,
) -> RemediationRow:
    """Create or update one remediation record.

    ``reset_evidence`` clears every spec-009 evidence field first — a NEW correction (a new PR
    or settings write) must not inherit the previous one's merge evidence or verification.
    """
    unknown = set(evidence) - _EVIDENCE_FIELDS
    if unknown:
        raise TypeError(f"unknown remediation fields: {sorted(unknown)}")
    row = await session.get(
        RemediationRow,
        {"connection_id": connection_id, "repo_id": repo_id, "check_id": check_id},
    )
    now = datetime.now(UTC)
    if row is None:
        row = RemediationRow(connection_id=connection_id, repo_id=repo_id, check_id=check_id)
        row.created_at = now  # set once, on creation
        session.add(row)
    if reset_evidence:
        for name in _EVIDENCE_FIELDS:
            setattr(row, name, None)
    row.kind = kind
    row.state = state
    row.pr_url = pr_url
    row.pr_number = pr_number
    row.idempotency_key = idempotency_key
    for name, value in evidence.items():
        setattr(row, name, value)
    row.updated_at = now
    await session.commit()
    return row


# ------------------------------------------------------------------- audit
async def append_audit(session: AsyncSession, entry: AuditLogEntry) -> AuditLogEntry:
    row = AuditRow(
        timestamp=entry.timestamp,
        connection_label=entry.connection_label,
        actor=entry.actor,
        repo_id=entry.repo_id,
        check_label=entry.check_label,
        result=entry.result,
        pr_url=entry.pr_url,
        check_id=entry.check_id,
        outcome=entry.outcome.value if entry.outcome else None,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    entry.id = row.id
    return entry


async def get_audit(session: AsyncSession, audit_id: int) -> AuditLogEntry | None:
    r = await session.get(AuditRow, audit_id)
    if r is None:
        return None
    return _audit_entry(r)


async def list_audit(session: AsyncSession, limit: int = 50) -> list[AuditLogEntry]:
    rows = (
        (await session.execute(select(AuditRow).order_by(AuditRow.id.desc()).limit(limit)))
        .scalars()
        .all()
    )
    return [_audit_entry(r) for r in rows]


def _audit_entry(r: AuditRow) -> AuditLogEntry:
    try:
        outcome = AuditOutcome(r.outcome) if r.outcome else None
    except ValueError:
        outcome = None
    return AuditLogEntry(
        id=r.id,
        timestamp=r.timestamp,
        connection_label=r.connection_label,
        actor=r.actor,
        repo_id=r.repo_id,
        check_label=r.check_label,
        result=r.result,
        pr_url=r.pr_url,
        check_id=r.check_id,
        outcome=outcome,
    )


async def next_pr_number(session: AsyncSession) -> int:
    """Monotonic PR number for demo corrections (prototype ``prCounter`` seeded at 142).

    Uses SQL ``MAX`` so the database returns one scalar instead of streaming every
    pr_number into Python to max() it (the table grows with every remediation)."""
    current = (await session.execute(select(func.max(RemediationRow.pr_number)))).scalar()
    return (current if current is not None else 142) + 1


# ------------------------------------------------------- github app registrations
async def get_app_registration(
    session: AsyncSession, base_url: str
) -> GitHubAppRegistration | None:
    """The GitHub App provisioned for ``base_url`` (one per host), or None."""
    return await session.get(GitHubAppRegistration, base_url)


async def upsert_app_registration(
    session: AsyncSession,
    *,
    base_url: str,
    app_id: str,
    slug: str,
    client_id: str | None,
    private_key_ciphertext: bytes,
    webhook_secret_ciphertext: bytes | None,
    client_secret_ciphertext: bytes | None,
) -> GitHubAppRegistration:
    """Create or replace the App registration for ``base_url`` (re-provisioning overwrites)."""
    row = await session.get(GitHubAppRegistration, base_url)
    if row is None:
        row = GitHubAppRegistration(base_url=base_url)
        session.add(row)
    row.app_id = app_id
    row.slug = slug
    row.client_id = client_id
    row.private_key_ciphertext = private_key_ciphertext
    row.webhook_secret_ciphertext = webhook_secret_ciphertext
    row.client_secret_ciphertext = client_secret_ciphertext
    row.created_at = datetime.now(UTC)
    await session.commit()
    return row


async def write_app_registration_if(
    session: AsyncSession,
    *,
    base_url: str,
    expected_app_id: str | None,
    app_id: str,
    slug: str,
    client_id: str | None,
    private_key_ciphertext: bytes,
    keep_secrets: bool = False,
) -> bool:
    """Write the App registration for ``base_url`` only if it is still what the caller read.

    ``expected_app_id=None`` inserts and fails if a registration appeared meanwhile (the
    primary key refuses the second row); otherwise the row is updated only while it still
    names ``expected_app_id``. ``keep_secrets`` leaves the stored webhook/client secrets in
    place (the same App re-keyed — GitHub never hands those back); otherwise they are cleared.
    Returns False when the condition failed (the caller rolls back and reports a conflict).
    Does NOT commit: the caller commits it with the rest of the change, in one transaction.
    """
    now = datetime.now(UTC)
    if expected_app_id is None:
        session.add(
            GitHubAppRegistration(
                base_url=base_url,
                app_id=app_id,
                slug=slug,
                client_id=client_id,
                private_key_ciphertext=private_key_ciphertext,
                webhook_secret_ciphertext=None,
                client_secret_ciphertext=None,
                created_at=now,
            )
        )
        try:
            await session.flush()
        except IntegrityError:
            await session.rollback()
            return False
        return True
    values: dict[str, Any] = {
        "app_id": app_id,
        "slug": slug,
        "client_id": client_id,
        "private_key_ciphertext": private_key_ciphertext,
        "created_at": now,
    }
    if not keep_secrets:
        values |= {"webhook_secret_ciphertext": None, "client_secret_ciphertext": None}
    result = await session.execute(
        update(GitHubAppRegistration)
        .where(
            GitHubAppRegistration.base_url == base_url,
            GitHubAppRegistration.app_id == expected_app_id,
        )
        .values(**values)
        .execution_options(synchronize_session="fetch")
    )
    return bool(getattr(result, "rowcount", 0))


async def delete_app_registration(
    session: AsyncSession, base_url: str, *, commit: bool = True
) -> bool:
    """Forget the stored GitHub App registration for ``base_url`` (drops its credentials).

    Returns True if a row was removed, False if none existed. Local-only: this discards
    Hangar's copy of the App's private key — it does not touch the App on GitHub (that is a
    manual delete the operator finishes via a deep link). ``commit=False`` leaves the commit
    to the caller (to land it with the audit entry that records it).
    """
    result = await session.execute(
        delete(GitHubAppRegistration).where(GitHubAppRegistration.base_url == base_url)
    )
    if commit:
        await session.commit()
    return bool(getattr(result, "rowcount", 0))


async def list_app_registrations(session: AsyncSession) -> list[GitHubAppRegistration]:
    """Every stored per-host App registration (non-secret fields used to surface 'forget')."""
    return list((await session.execute(select(GitHubAppRegistration))).scalars().all())
