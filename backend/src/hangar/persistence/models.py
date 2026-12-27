"""SQLAlchemy ORM models (SQLite/Postgres) and domain conversion.

Findings are *derived* (repo snapshot × active policy × remediation overlay), so they
are not stored. We persist connections, repo snapshots, in-flight remediations, the
single policy, and the append-only audit log. The same logical repo name under two
connections is two distinct rows keyed on the composite ``(id, connection_id)`` PK, and
every access path resolves by that pair — never by name alone (Constitution I).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
)
from sqlalchemy import false as sa_false
from sqlalchemy.orm import Mapped, mapped_column

from hangar.domain.checks import CATALOG
from hangar.domain.models import (
    AlertCounts,
    ApplicabilityOverride,
    Capability,
    CIStatus,
    ProviderConnection,
    PullRequestSummary,
    Repo,
    RepoTrait,
    SyncErrorCode,
    TraitObservation,
    UnknownReason,
)
from hangar.persistence.db import Base

# An unrecognized stored reason is dropped (reads as "undeterminable") rather than raising.
_UNKNOWN_REASON_VALUES = frozenset(r.value for r in UnknownReason)
_SYNC_ERROR_VALUES = frozenset(e.value for e in SyncErrorCode)
_TRAIT_VALUES = frozenset(t.value for t in RepoTrait)


def traits_from_json(raw: object) -> dict[RepoTrait, TraitObservation] | None:
    """Stored repository facts (spec 018), tolerant of what a later or earlier build wrote.

    ``None`` stays ``None`` (a snapshot recorded before facts existed). An unknown fact key or
    a malformed entry is dropped; an unknown reason is dropped; a stored ``value`` that is not
    a bool reads as undetermined — never as ``no`` (Constitution VIII).
    """
    if not isinstance(raw, dict):
        return None
    out: dict[RepoTrait, TraitObservation] = {}
    for key, obs in raw.items():
        if key not in _TRAIT_VALUES or not isinstance(obs, dict):
            continue
        value = obs.get("value")
        reason = obs.get("reason")
        evidence = obs.get("evidence")
        out[RepoTrait(key)] = TraitObservation(
            value=value if isinstance(value, bool) else None,
            evidence=evidence if isinstance(evidence, str) else "",
            reason=UnknownReason(reason) if reason in _UNKNOWN_REASON_VALUES else None,
        )
    return out


def traits_to_json(traits: dict[RepoTrait, TraitObservation] | None) -> dict | None:
    if traits is None:
        return None
    return {
        t.value: {
            "value": o.value,
            "evidence": o.evidence,
            "reason": o.reason.value if o.reason is not None else None,
        }
        for t, o in traits.items()
    }


def overrides_from_json(raw: object) -> dict[str, ApplicabilityOverride]:
    """Stored applicability overrides (spec 018). An entry for a check no longer in the catalog
    is kept in storage but ignored here (a catalog removal must not fail a read); a malformed
    entry is ignored."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, ApplicabilityOverride] = {}
    for check_id, entry in raw.items():
        if check_id not in CATALOG or not isinstance(entry, dict):
            continue
        try:
            out[check_id] = ApplicabilityOverride.model_validate(entry)
        except ValueError:
            continue
    return out


class ConnectionRow(Base):
    __tablename__ = "connections"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(String(128))
    provider_type: Mapped[str] = mapped_column(String(32))
    scope: Mapped[str] = mapped_column(String(128))
    auth_mode: Mapped[str] = mapped_column(String(128))
    # Org/user that owns the repos (first-class; defaults to the label suffix at creation).
    owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Provider browser host for this connection (github.com by default; an enterprise host
    # for GHES/GHEC). Opaque to the core — the adapter derives API/UI URLs from it.
    base_url: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default="https://github.com",
        server_default="https://github.com",
    )
    credential_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # Per-connection webhook HMAC secret (encrypted at rest). When null, the inbound
    # webhook falls back to the global HANGAR_WEBHOOK_SECRET.
    webhook_secret_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # Seeded demo fixture (spec 003, #205). Only demo rows reach the offline simulator; a live
    # row without a readable credential fails closed instead.
    is_demo: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa_false()
    )
    granted_capabilities: Mapped[list[str]] = mapped_column(JSON, default=list)
    app_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    installation_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Optional repo allowlist (JSON list of repo names). NULL = watch all repos the
    # credential can see; a list scopes the connection to exactly those repos.
    repo_allowlist: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    # Last SUCCESSFUL observation (an attempt with outcome ok) — spec 006 FR-002.
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Latest attempt, whatever its outcome, and its SyncAttempt summary (spec 006 FR-001).
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempt: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # When the provider was first seen refusing the stored credential (#210): set by a sync or
    # a repo listing that the provider answered with a credential rejection, cleared when the
    # provider accepts the credential again or the operator replaces/reconnects it.
    credential_rejected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def to_domain(self) -> ProviderConnection:
        return ProviderConnection(
            id=self.id,
            label=self.label,
            provider_type=self.provider_type,
            scope=self.scope,
            auth_mode=self.auth_mode,
            owner=self.owner or "",  # empty → ProviderConnection derives it from the label
            base_url=self.base_url or "https://github.com",
            granted_capabilities={Capability(c) for c in (self.granted_capabilities or [])},
            app_id=self.app_id,
            installation_id=self.installation_id,
            repo_allowlist=list(self.repo_allowlist) if self.repo_allowlist is not None else None,
            last_sync_at=self.last_sync_at,
            last_attempt_at=self.last_attempt_at,
            last_attempt=dict(self.last_attempt) if self.last_attempt is not None else None,
            has_credential=self.credential_ciphertext is not None,
            is_demo=bool(self.is_demo),
        )


class RepoRow(Base):
    __tablename__ = "repos"

    # Composite key: the SAME repo name under two connections is two distinct rows,
    # each attributed and evaluated independently (data-model.md; FR-023). Keying on
    # name alone would let one connection's sync silently overwrite another's snapshot.
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    connection_id: Mapped[str] = mapped_column(
        ForeignKey("connections.id", ondelete="CASCADE"), primary_key=True
    )
    description: Mapped[str] = mapped_column(Text, default="")
    default_branch: Mapped[str] = mapped_column(String(64), default="main")
    open_prs: Mapped[int] = mapped_column(Integer, default=0)
    bot_prs: Mapped[int] = mapped_column(Integer, default=0)
    ci_status: Mapped[str] = mapped_column(String(8), default="none")
    alerts: Mapped[dict] = mapped_column(JSON, default=dict)
    release_pending_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fails: Mapped[list[str]] = mapped_column(JSON, default=list)
    unknowns: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Check ids the detector evaluated in this snapshot; NULL = a row stored before this
    # column existed (nothing counts as evaluated — no pass by omission, #204).
    evaluated: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # {check_id: UnknownReason} for each unknown; NULL/absent reads as "undeterminable".
    unknown_reasons: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # {check_id: reason} opt-outs from the repo's committed .hangar.json; NULL/absent = none.
    suppressions: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # SPDX id of the detected license (e.g. "MIT"); NULL when absent/unidentifiable.
    license_spdx: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Captured open PRs (title/number/url/kind/created_at/draft) for the activity strip.
    pull_requests: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Last successful observation (fresh read or revalidated 304).
    last_evaluated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Spec 006 freshness: last attempt, its error code (NULL after a success), the provider's
    # stable repo id (rename matching) and the webhook ordering state (R7):
    # {"watermark": iso, "ci_at": iso|null, "prs": {"<n>": {"open", "bot", "at"}}}.
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sync_error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provider_repo_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_state: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Default-branch head SHA the snapshot's file checks were read at (#222); NULL = unknown.
    observed_revision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Preview checks this repo accepted into its own score (issue #263):
    # {check_id: {"by": actor, "at": iso}}. Written only by the acceptance endpoints — the
    # poller never touches it, so a sync cannot accept or drop a check. NULL = none.
    accepted_checks: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # {check_id: detail} — repo-specific evidence a detector recorded (e.g. which README badge
    # is out of order). Replaced on every observation; NULL = none.
    check_details: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Repository facts the adapter observed (spec 018):
    # {trait: {"value": bool|null, "evidence": str, "reason": str|null}}. Replaced on every
    # observation; NULL = a snapshot recorded before facts existed (awaits the next sync).
    traits: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Operator applicability overrides (spec 018):
    # {check_id: {"decision", "reason", "by", "at"}}. Written only by the override endpoints —
    # the poller never touches it. NULL = none.
    applicability_overrides: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    def to_domain(self) -> Repo:
        a = self.alerts or {}
        return Repo(
            id=self.id,
            connection_id=self.connection_id,
            description=self.description,
            default_branch=self.default_branch,
            open_prs=self.open_prs,
            bot_prs=self.bot_prs,
            ci_status=CIStatus(self.ci_status),
            alerts=AlertCounts(
                critical=a.get("critical", a.get("c", 0)),
                high=a.get("high", a.get("h", 0)),
                moderate=a.get("moderate", a.get("m", 0)),
                low=a.get("low", a.get("l", 0)),
            ),
            release_pending_days=self.release_pending_days,
            fails=list(self.fails or []),
            unknowns=list(self.unknowns or []),
            evaluated=list(self.evaluated) if self.evaluated is not None else None,
            unknown_reasons={
                k: UnknownReason(v)
                for k, v in (self.unknown_reasons or {}).items()
                if v in _UNKNOWN_REASON_VALUES
            },
            suppressions=dict(self.suppressions or {}),
            license_spdx=self.license_spdx,
            pull_requests=[PullRequestSummary(**p) for p in (self.pull_requests or [])],
            last_evaluated_at=self.last_evaluated_at,
            last_attempt_at=self.last_attempt_at,
            sync_error=(
                SyncErrorCode(self.sync_error)
                if self.sync_error in _SYNC_ERROR_VALUES
                else (SyncErrorCode.error if self.sync_error else None)
            ),
            provider_repo_id=self.provider_repo_id,
            observed_revision=self.observed_revision,
            revision_superseded=bool((self.event_state or {}).get("revision_superseded")),
            accepted_checks=sorted((self.accepted_checks or {}).keys()),
            check_details={
                str(k): str(v) for k, v in (self.check_details or {}).items() if isinstance(v, str)
            },
            traits=traits_from_json(self.traits),
            applicability_overrides=overrides_from_json(self.applicability_overrides),
        )


class RemediationRow(Base):
    __tablename__ = "remediations"

    # Connection-scoped: the same repo name under two connections has independent
    # remediation state, mirroring RepoRow's composite key. Keying on repo_id alone would
    # let a fix opened on one connection's repo overlay another connection's same-named repo.
    connection_id: Mapped[str] = mapped_column(String(64), primary_key=True, default="")
    repo_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    check_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(16))
    pr_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Spec 009 — every column below is nullable; a row written before them reads as "no
    # evidence recorded", never as evidence.
    simulated: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    branch: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Merge evidence: the PR as the provider last reported it.
    pr_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    merged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    merge_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pr_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Settings evidence: when the write was accepted and what the provider read back.
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    readback: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Verification, recorded separately from the evidence above: the fresh evaluation.
    verification: Mapped[str | None] = mapped_column(String(16), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_revision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reconcile_error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditRow(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    connection_label: Mapped[str] = mapped_column(String(128))
    actor: Mapped[str] = mapped_column(String(128))
    repo_id: Mapped[str] = mapped_column(String(128))
    check_label: Mapped[str] = mapped_column(String(128))
    result: Mapped[str] = mapped_column(String(256))
    pr_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    check_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)


class BulkRunRow(Base):
    """One bulk remediation run: a frozen plan for one check over one filter (spec 011).

    Durable history: no foreign key to connections, so a run outlives a connection's removal
    just as the audit log does. Counts are never stored here — they are computed from
    :class:`BulkTargetRow` on every read.
    """

    __tablename__ = "bulk_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    check_id: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(32))
    connection_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)
    requested_targets: Mapped[list | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    planned_by: Mapped[str] = mapped_column(String(128))
    confirmed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The executing process's token and how long its claim lasts (restart detection, D7).
    lease_owner: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BulkTargetRow(Base):
    """One ``(connection, repo)`` of a bulk run, keyed by the pair — never the name alone."""

    __tablename__ = "bulk_targets"
    __table_args__ = (Index("ix_bulk_targets_repo", "connection_id", "repo_id"),)

    run_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    connection_id: Mapped[str] = mapped_column(String(64))
    # The label as it was when planned, so history still reads after the connection is gone.
    connection_label: Mapped[str] = mapped_column(String(128))
    repo_id: Mapped[str] = mapped_column(String(128))
    disposition: Mapped[str] = mapped_column(String(16))
    exclusion_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    plan: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    plan_digest: Mapped[str | None] = mapped_column(String(80), nullable=True)
    state: Mapped[str] = mapped_column(String(16))
    outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pr_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    deep_link_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    audit_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    actor: Mapped[str | None] = mapped_column(String(128), nullable=True)
    detail: Mapped[str | None] = mapped_column(String(256), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PolicyRow(Base):
    __tablename__ = "policy"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default="default")
    name: Mapped[str] = mapped_column(String(128), default="Fleet baseline")
    entries: Mapped[list] = mapped_column(JSON, default=list)
    # The catalog version the policy was last reviewed against (issue #263). NULL = a policy
    # stored before catalog versions existed, read as version 1.
    catalog_version: Mapped[int | None] = mapped_column(Integer, nullable=True)


class ScoreSetEventRow(Base):
    """One change to a scored check set, and who made it (issue #263).

    The score history's annotations: when a preview check is accepted (at install, policy or
    repo scope), a repo's acceptance is withdrawn, or a policy toggle adds or removes a scored
    check, one row records the checks added/removed and a short annotation such as
    ``+1 check (readme_badges)`` — so a score drop caused by a new rule never reads as repos
    getting worse. Append-only; no foreign keys, so history outlives a connection or repo.
    """

    __tablename__ = "score_set_events"
    __table_args__ = (Index("ix_score_set_events_repo", "connection_id", "repo_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor: Mapped[str] = mapped_column(String(128))
    scope: Mapped[str] = mapped_column(String(16))
    policy_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    connection_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    repo_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    added: Mapped[list] = mapped_column(JSON, default=list)
    removed: Mapped[list] = mapped_column(JSON, default=list)
    catalog_version_before: Mapped[int | None] = mapped_column(Integer, nullable=True)
    catalog_version_after: Mapped[int | None] = mapped_column(Integer, nullable=True)
    annotation: Mapped[str] = mapped_column(String(512))


class GitHubAppRegistration(Base):
    """A GitHub App provisioned via the manifest flow — **one per browser host**.

    Keyed on ``base_url`` so a single Hangar can hold a distinct App for github.com, a GHEC
    data-residency tenant, and a GHES instance. Each installation-connection references it by
    host + ``app_id`` and stores only its own ``installation_id``; this lets a later "Connect"
    on another org reuse the same App instead of creating a new one. All secret material (the
    private-key PEM, webhook + client secrets) is Fernet-encrypted at rest (FR-032).
    """

    __tablename__ = "github_app_registrations"

    base_url: Mapped[str] = mapped_column(String(255), primary_key=True)
    app_id: Mapped[str] = mapped_column(String(32))
    slug: Mapped[str] = mapped_column(String(128))
    client_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    private_key_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    webhook_secret_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    client_secret_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentTokenRow(Base):
    """An operator-issued MCP agent token (spec 008).

    Only the SHA-256 digest of the plaintext is stored; the plaintext is shown once at issue.
    A token is honoured only under ``issued_access_mode`` and while ``issued_by`` (with the
    recorded OIDC ``sub``/groups) still passes the current allowlist, so a mode change or an
    allowlist removal invalidates it (spec 003 boundary).
    """

    __tablename__ = "agent_tokens"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    token_hash: Mapped[str] = mapped_column(String(64))
    scopes: Mapped[list] = mapped_column(JSON, default=list)
    connection_ids: Mapped[list] = mapped_column(JSON, default=list)
    # [{connection_id, repo_id}] — None means every repo of the listed connections.
    repos: Mapped[list | None] = mapped_column(JSON, nullable=True)
    issued_by: Mapped[str] = mapped_column(String(128))
    issuer_sub: Mapped[str | None] = mapped_column(String(256), nullable=True)
    issuer_groups: Mapped[list | None] = mapped_column(JSON, nullable=True)
    issued_access_mode: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentVerificationRow(Base):
    """One bounded single-repo re-evaluation requested by an agent (spec 008).

    Keyed by its own id and always scoped by ``(connection_id, repo_id)``. ``before`` is the
    cached determination (with the remediation overlay, as the UI showed it); ``after`` is read
    from the fresh snapshot WITHOUT the overlay, so only a fresh provider read can verify.
    """

    __tablename__ = "agent_verifications"
    __table_args__ = (Index("ix_agent_verifications_repo", "connection_id", "repo_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    token_id: Mapped[str] = mapped_column(String(32))
    connection_id: Mapped[str] = mapped_column(String(64))
    repo_id: Mapped[str] = mapped_column(String(128))
    check_ids: Mapped[list] = mapped_column(JSON, default=list)
    expected_revision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The default-branch head the verifying read evaluated (#222); NULL = not reported.
    observed_revision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(48), nullable=True)
    before: Mapped[dict] = mapped_column(JSON, default=dict)
    after: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    fresh_snapshot: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa_false()
    )
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentFixRequestRow(Base):
    """One agent fix-PR attempt that reached the write path (spec 012).

    Durable and connection-scoped: the per-token and per-repository limits are counted from
    these rows (the audit log keys by connection *label*, which is not unique), and a repeated
    ``plan_id`` is answered from here without a second write. No foreign keys: history
    outlives a connection's removal, as the audit log does.
    """

    __tablename__ = "agent_fix_requests"
    __table_args__ = (
        Index("ix_agent_fix_requests_token", "token_id", "requested_at"),
        Index("ix_agent_fix_requests_repo", "connection_id", "repo_id", "requested_at"),
        Index("ix_agent_fix_requests_plan", "plan_hash"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    token_id: Mapped[str] = mapped_column(String(32))
    connection_id: Mapped[str] = mapped_column(String(64))
    repo_id: Mapped[str] = mapped_column(String(128))
    check_id: Mapped[str] = mapped_column(String(64))
    plan_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pr_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    audit_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[str | None] = mapped_column(String(256), nullable=True)


class InstallSettingRow(Base):
    """One install-level setting an operator changed from inside Hangar.

    Keyed by a fixed setting name (today only ``agent_access_enabled``). A row exists only once
    someone has made a choice in the UI; until then the setting follows its environment
    variable, so an upgraded install behaves exactly as before. Who changed it and when are
    kept here for the screen; the audit log keeps the full history.
    """

    __tablename__ = "install_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[str] = mapped_column(String(128))
