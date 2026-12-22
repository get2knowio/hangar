"""Agent read services: resolve a remote, list findings, explain a fix (spec 008).

Everything here is cache-served and provider-neutral. Findings come from the very presenter
the UI's repo-detail endpoint uses (:func:`build_repo_detail`), so an agent and an operator
looking at the same evaluation see the same determinations, unknown reasons, remediation kinds
and score — by construction, and pinned by a test.

Repository-derived text (descriptions, ``.hangar.json`` reasons) is untrusted: it is returned
only in ``untrusted_*`` fields after :func:`untrusted`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.agent_contract import (
    UNTRUSTED_MAX_CHARS,
    AgentErrorCode,
    AgentFinding,
    CheckApplicability,
    CheckRef,
    DeterminationCounts,
    EffectivePolicy,
    FindingsPage,
    FixPlan,
    Freshness,
    Handoff,
    PlanObserved,
    PlanOverride,
    ProviderConstraints,
    RepoCandidate,
    ResolveResult,
)
from hangar.auth.agent_tokens import AgentPrincipal, agent_http_error
from hangar.config import get_settings
from hangar.domain.checks import CATALOG
from hangar.domain.models import (
    Determination,
    Policy,
    ProviderConnection,
    RemediationKind,
    RemediationTier,
    Repo,
    ScoreBreakdown,
    UnknownReason,
    kind_for_tier,
)
from hangar.domain.policy import RemediationMap
from hangar.persistence import repositories as repo_store
from hangar.persistence.models import RepoRow
from hangar.services.repo_detail import build_repo_detail
from hangar.services.sync import is_stale

OBSERVED_REVISION_UNAVAILABLE = (
    "provider_does_not_report_revision: this connection's provider (the offline demo "
    "simulation) does not record which commit a snapshot read, so the evaluated revision is "
    "unknown"
)
REVISION_SUPERSEDED = (
    "revision_superseded: a webhook delivery changed this snapshot after its last full read, "
    "so it no longer reflects one evaluated commit; the next read records the revision again"
)
REVISION_NOT_OBSERVED = (
    "revision_not_observed: the last read could not determine the default-branch head commit "
    "(an empty repository, an unreadable branch, or a snapshot stored before Hangar recorded "
    "revisions)"
)


def observed_revision(repo: Repo, connection: ProviderConnection) -> tuple[str | None, str | None]:
    """The commit the snapshot's checks were read at, or None with the reason (issue #222)."""
    if connection.is_demo:
        return None, OBSERVED_REVISION_UNAVAILABLE
    if repo.observed_revision:
        return repo.observed_revision, None
    if repo.revision_superseded:
        return None, REVISION_SUPERSEDED
    return None, REVISION_NOT_OBSERVED


# =====================================================================  untrusted text
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    re.compile(r"\bhgr_at_[0-9a-f]{12}_[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\b(bearer|token|password|passwd|secret)\s*[:=]\s*\S+"),
    re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),
]


def redact(text: str) -> str:
    out = text
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[redacted]", out)
    return out


def untrusted(text: str | None, limit: int = UNTRUSTED_MAX_CHARS) -> str | None:
    """Sanitize repository-derived text: strip control chars, redact secrets, truncate."""
    if not text:
        return None
    cleaned = redact(_CONTROL.sub(" ", text)).strip()
    if len(cleaned) > limit:
        cleaned = cleaned[: limit - 1].rstrip() + "…"
    return cleaned or None


# ==========================================================================  remotes
class RemoteError(Exception):
    def __init__(self, code: AgentErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class RemoteIdentity:
    host: str
    segments: tuple[str, ...]  # path segments, `.git` stripped from the last
    ssh: bool


_SCP = re.compile(r"^(?:(?P<user>[A-Za-z0-9._~-]+)@)?(?P<host>[A-Za-z0-9.-]+):(?P<path>[^:].*)$")
_URL_SCHEMES = {"https", "http", "ssh", "git+ssh", "ssh+git"}


def parse_remote(remote: str) -> RemoteIdentity:
    """Parse a Git remote locally — never contacting it. Raises :class:`RemoteError`.

    Accepts scp-style (``git@host:owner/repo.git``), ``ssh://`` and ``http(s)://`` remotes.
    A remote that carries credentials is refused, and the refusal never repeats them.
    """
    value = remote.strip()
    if not value or any(c.isspace() for c in value):
        raise RemoteError(AgentErrorCode.invalid_remote, "The remote is empty or has spaces.")
    if "://" in value:
        try:
            parts = urlsplit(value)
            _ = parts.port  # raises ValueError on a malformed port
        except ValueError as exc:
            raise RemoteError(
                AgentErrorCode.invalid_remote, "The remote URL is malformed."
            ) from exc
        scheme = parts.scheme.lower()
        if scheme not in _URL_SCHEMES:
            raise RemoteError(
                AgentErrorCode.invalid_remote,
                f"Unsupported remote scheme '{scheme}'. Use an https or ssh remote.",
            )
        is_ssh = scheme != "https" and scheme != "http"
        if parts.password is not None or (not is_ssh and parts.username is not None):
            raise RemoteError(
                AgentErrorCode.credentials_in_remote,
                "The remote URL embeds credentials; Hangar refuses it and did not store it.",
            )
        if parts.query or parts.fragment:
            raise RemoteError(
                AgentErrorCode.invalid_remote, "The remote URL must not carry a query or fragment."
            )
        host = (parts.hostname or "").lower().rstrip(".")
        path = parts.path
    else:
        m = _SCP.match(value)
        if m is None:
            raise RemoteError(
                AgentErrorCode.invalid_remote,
                "Not a recognised Git remote. Pass the output of `git remote get-url origin`.",
            )
        is_ssh = True
        host = m.group("host").lower().rstrip(".")
        path = m.group("path")
    segments = [s for s in path.split("/") if s]
    if segments and segments[-1].lower().endswith(".git"):
        segments[-1] = segments[-1][:-4]
    if not host or len(segments) < 2 or any(s in {".", ".."} or not s for s in segments):
        raise RemoteError(
            AgentErrorCode.invalid_remote, "The remote must name a host, an owner and a repository."
        )
    return RemoteIdentity(host=host, segments=tuple(segments), ssh=is_ssh)


def match_connection(identity: RemoteIdentity, connection: ProviderConnection) -> str | None:
    """Return the repo name the remote names on ``connection``, or None if it is elsewhere.

    Generic URL handling against the connection's opaque ``base_url`` and ``owner`` — no
    platform host is assumed. An https remote must carry the base URL's path prefix (a Gitea
    served under ``/git``); an ssh remote may omit it (ssh paths have no web prefix).
    """
    try:
        base = urlsplit(connection.base_url)
    except ValueError:
        return None
    base_host = (base.hostname or "").lower().rstrip(".")
    if not base_host or base_host != identity.host:
        return None
    prefix = tuple(s for s in base.path.split("/") if s)
    segs = identity.segments
    candidates = [segs[len(prefix) :]] if segs[: len(prefix)] == prefix else []
    if identity.ssh and prefix:
        candidates.append(segs)
    for rest in candidates:
        if len(rest) == 2 and rest[0].casefold() == connection.owner.casefold():
            return rest[1]
    return None


async def resolve_remote(
    session: AsyncSession, principal: AgentPrincipal, remote_url: str, connection_id: str | None
) -> ResolveResult:
    try:
        identity = parse_remote(remote_url)
    except RemoteError as exc:
        raise agent_http_error(
            422,
            exc.code,
            exc.message,
            "Pass a credential-free remote, e.g. the output of `git remote get-url origin` "
            "with any user:password@ removed.",
        ) from exc

    conn_ids = list(principal.connection_ids)
    if connection_id is not None:
        conn_ids = [c for c in conn_ids if c == connection_id]
    matches: list[tuple[ProviderConnection, RepoRow]] = []
    for cid in conn_ids:
        row = await repo_store.get_connection_row(session, cid)
        if row is None:
            continue
        connection = row.to_domain()
        name = match_connection(identity, connection)
        if name is None:
            continue
        # Only the synced inventory — never a guess from the basename.
        repo_rows = (
            (await session.execute(select(RepoRow).where(RepoRow.connection_id == cid)))
            .scalars()
            .all()
        )
        for r in repo_rows:
            if r.id.casefold() == name.casefold() and principal.allows_repo(cid, r.id):
                matches.append((connection, r))
    if not matches:
        raise agent_http_error(
            404,
            AgentErrorCode.repo_not_found,
            "No repository in this token's Hangar inventory matches that remote.",
            "Check the remote, or ask the operator to add/sync the repository and include its "
            "connection in this agent token's scope.",
        )
    if len(matches) > 1:
        raise agent_http_error(
            409,
            AgentErrorCode.ambiguous_remote,
            "Several connections hold a repository matching that remote.",
            "Call hangar_resolve_repo again with connection_id set to one of the candidates.",
            candidates=[
                RepoCandidate(connection_id=c.id, connection_label=c.label, repo_id=r.id)
                for c, r in matches
            ],
        )
    connection, r = matches[0]
    base = urlsplit(connection.base_url)
    prefix = "/".join(s for s in base.path.split("/") if s)
    canonical = "/".join(p for p in (identity.host, prefix, connection.owner, r.id) if p)
    return ResolveResult(
        connection_id=connection.id,
        connection_label=connection.label,
        repo_id=r.id,
        provider=connection.provider_type,
        simulated=connection.is_demo,
        canonical_remote=canonical,
        default_branch=r.default_branch,
        matched_on=["host", "owner", "name"],
    )


# =====================================================================  repo context
@dataclass(slots=True)
class RepoContext:
    repo: Repo
    connection: ProviderConnection
    policy: Policy
    remediations: RemediationMap
    pr_urls: dict[tuple[str, str, str], str | None]
    pr_numbers: dict[tuple[str, str, str], int | None]
    detail: dict[str, Any]

    @property
    def checks(self) -> list[dict[str, Any]]:
        # The checks scored for this repo. Preview checks (issue #263) are shown on Repo Detail
        # but are not part of the agent surface until an operator accepts them into the score.
        return [
            c for g in self.detail["check_groups"] for c in g["checks"] if c.get("scored", True)
        ]


def repo_not_found() -> Exception:
    return agent_http_error(
        404,
        AgentErrorCode.repo_not_found,
        "That repository is not in this token's Hangar inventory.",
        "Resolve the repository with hangar_resolve_repo, or ask the operator to widen the "
        "token's scope.",
    )


async def load_repo_context(
    session: AsyncSession, principal: AgentPrincipal, connection_id: str, repo_id: str
) -> RepoContext:
    """Load exactly what the UI's repo-detail endpoint loads. 404 for anything out of scope —
    the same answer as for a repo that does not exist, so scope is not an existence oracle."""
    if not principal.allows_repo(connection_id, repo_id):
        raise repo_not_found()
    repo = await repo_store.get_repo(session, repo_id, connection_id)
    conn_row = await repo_store.get_connection_row(session, connection_id)
    if repo is None or conn_row is None:
        raise repo_not_found()
    connection = conn_row.to_domain()
    policy = await repo_store.get_policy(session)
    remediations, pr_urls, pr_numbers = await repo_store.remediation_map_and_pr_urls_for_repo(
        session, connection_id, repo_id
    )
    detail = build_repo_detail(repo, connection, policy, remediations, pr_urls, pr_numbers)
    return RepoContext(repo, connection, policy, remediations, pr_urls, pr_numbers, detail)


def _digest(payload: Any, n: int) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:n]


def policy_version(policy: Policy) -> str:
    return "pv_" + _digest([e.model_dump(mode="json") for e in policy.entries], 16)


def evaluation_id(ctx: RepoContext) -> str:
    """Digest of everything a finding derives from; changes whenever any finding could."""
    r = ctx.repo
    overlay = sorted(
        [k[2], v.value]
        for k, v in ctx.remediations.items()
        if k[0] == r.connection_id and k[1] == r.id
    )
    payload = {
        "connection_id": r.connection_id,
        "repo_id": r.id,
        "last_evaluated_at": r.last_evaluated_at.isoformat() if r.last_evaluated_at else None,
        "fails": sorted(r.fails),
        "unknowns": sorted(r.unknowns),
        "unknown_reasons": {k: v.value for k, v in sorted(r.unknown_reasons.items())},
        "evaluated": sorted(r.evaluated) if r.evaluated is not None else None,
        "suppressions": sorted(r.suppressions),
        # An operator override flips a finding between applicable and not (spec 018) without a
        # sync, so the id must move with it (review finding 3).
        "applicability_overrides": {
            k: v.decision for k, v in sorted(r.applicability_overrides.items())
        },
        "policy": [e.model_dump(mode="json") for e in ctx.policy.entries if e.enabled],
        "overlay": overlay,
        "pr_urls": sorted([k[2], v] for k, v in ctx.pr_urls.items() if v),
    }
    return "ev_" + _digest(payload, 24)


def stale_evaluation(current: str) -> Exception:
    return agent_http_error(
        409,
        AgentErrorCode.stale_evaluation,
        "Hangar's evaluation of this repository changed since that id was issued.",
        "Call hangar_list_findings again and use the new evaluation_id.",
        current_evaluation_id=current,
    )


def _freshness(repo: Repo) -> Freshness:
    settings = get_settings()
    at = repo.last_evaluated_at
    if at is not None and at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    age = int((datetime.now(UTC) - at).total_seconds()) if at else None
    return Freshness(
        evaluated_at=at,
        age_seconds=age,
        stale=is_stale(repo.last_evaluated_at),
        stale_after_seconds=settings.stale_after_seconds,
    )


# =========================================================================  findings
_COUNT_FIELD = {
    Determination.fail: "fail",
    Determination.unknown: "unknown",
    Determination.suppressed: "suppressed",
    Determination.working: "working",
    Determination.pending: "pending",
    Determination.remediated: "remediated",
    Determination.verified_pass: "verified_pass",
    Determination.not_applicable: "not_applicable",
}


def parse_determinations(raw: str | None) -> list[Determination]:
    if raw is None or not raw.strip():
        return [Determination.fail]
    out: list[Determination] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            d = Determination(part)
        except ValueError:
            raise agent_http_error(
                422,
                AgentErrorCode.invalid_determination,
                f"Unknown determination '{part[:40]}'.",
                "Use any of: " + ", ".join(x.value for x in Determination) + ".",
            ) from None
        if d not in out:
            out.append(d)
    return out or [Determination.fail]


def _encode_cursor(ev: str, offset: int, flt: list[Determination]) -> str:
    raw = json.dumps({"e": ev, "o": offset, "f": [d.value for d in flt]}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[str, int, list[str]]:
    try:
        pad = "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(cursor + pad))
        ev, off, flt = data["e"], int(data["o"]), list(data["f"])
        if not isinstance(ev, str) or off < 0:
            raise ValueError
        return ev, off, [str(f) for f in flt]
    except (ValueError, KeyError, TypeError, binascii.Error, json.JSONDecodeError):
        raise agent_http_error(
            422,
            AgentErrorCode.invalid_cursor,
            "The cursor is not one Hangar issued.",
            "Start again without a cursor.",
        ) from None


def _finding(c: dict[str, Any]) -> AgentFinding:
    check = CATALOG[c["id"]]
    det = Determination(c["determination"])
    suppressed = det is Determination.suppressed
    return AgentFinding(
        check_id=c["id"],
        label=c["label"],
        group=check.group,
        determination=det,
        unknown_reason=UnknownReason(c["unknown_reason"]) if c["unknown_reason"] else None,
        status=c["status"],
        kind=RemediationKind(c["kind"]),
        # A suppression's evidence IS repository text; keep it out of the trusted field.
        evidence="Suppressed by the repository's .hangar.json" if suppressed else c["evidence"],
        doc_url=check.doc_url,
        open_pr_url=c["open_pr_url"],
        open_pr_number=c["open_pr_number"],
        untrusted_suppression_reason=untrusted(c["suppressed_reason"]) if suppressed else None,
        applicability=CheckApplicability.model_validate(c["applicability"]),
    )


def _compliance(
    score: ScoreBreakdown, counts: DeterminationCounts, stale: bool
) -> tuple[bool, str]:
    reasons = []
    if not score.measured:
        reasons.append(
            "the score is not measured"
            + (f" ({score.unmeasured_reason.value})" if score.unmeasured_reason else "")
        )
    if score.coverage_pct is not None and score.coverage_pct < 100:
        reasons.append(f"coverage is {score.coverage_pct}%")
    for name in ("fail", "unknown", "pending", "working", "remediated"):
        n = getattr(counts, name)
        if n:
            reasons.append(f"{n} {name}")
    if stale:
        reasons.append("the snapshot is stale")
    if reasons:
        return False, "Compliance is not established: " + "; ".join(reasons) + "."
    return True, "Every enabled, unsuppressed check holds a verified pass from a fresh snapshot."


async def list_findings(
    session: AsyncSession,
    principal: AgentPrincipal,
    connection_id: str,
    repo_id: str,
    *,
    determinations: str | None,
    cursor: str | None,
    limit: int,
) -> FindingsPage:
    ctx = await load_repo_context(session, principal, connection_id, repo_id)
    ev = evaluation_id(ctx)
    flt = parse_determinations(determinations)
    offset = 0
    if cursor:
        c_ev, offset, c_flt = _decode_cursor(cursor)
        if c_flt != [d.value for d in flt]:
            raise agent_http_error(
                422,
                AgentErrorCode.invalid_cursor,
                "The cursor belongs to a different determinations filter.",
                "Repeat the original filter with this cursor, or start again without one.",
            )
        if c_ev != ev:
            raise stale_evaluation(ev)

    all_findings = [_finding(c) for c in ctx.checks]
    counts = DeterminationCounts()
    for f in all_findings:
        field = _COUNT_FIELD[f.determination]
        setattr(counts, field, getattr(counts, field) + 1)
    matching = [f for f in all_findings if f.determination in flt]
    page = matching[offset : offset + limit]
    next_offset = offset + len(page)
    score = ScoreBreakdown.model_validate(ctx.detail["score"])
    fresh = _freshness(ctx.repo)
    established, note = _compliance(score, counts, fresh.stale)
    revision, revision_reason = observed_revision(ctx.repo, ctx.connection)
    return FindingsPage(
        evaluation_id=ev,
        connection_id=connection_id,
        repo_id=repo_id,
        provider=ctx.connection.provider_type,
        simulated=ctx.connection.is_demo,
        default_branch=ctx.repo.default_branch,
        observed_revision=revision,
        observed_revision_unavailable_reason=revision_reason,
        policy_version=policy_version(ctx.policy),
        freshness=fresh,
        score=score,
        coverage_pct=score.coverage_pct,
        counts=counts,
        compliance_established=established,
        compliance_note=note,
        filter=flt,
        total_matching=len(matching),
        findings=page,
        next_cursor=_encode_cursor(ev, next_offset, flt) if next_offset < len(matching) else None,
        untrusted_description=untrusted(ctx.repo.description),
    )


# =========================================================================  fix plan
_STATE_GUIDANCE: dict[Determination, str] = {
    Determination.verified_pass: "The last provider read already verified this check; no "
    "change is needed.",
    Determination.remediated: "Hangar recorded a fix, but no provider read has confirmed it. "
    "Do not make a second change; call hangar_verify_fix to confirm it.",
    Determination.pending: "A Hangar pull request for this check is already open. Do not open "
    "a second one; get the existing PR reviewed and merged, then verify.",
    Determination.working: "Hangar is submitting a correction right now; wait and list the "
    "findings again.",
    Determination.suppressed: "This repository opts out of the check in .hangar.json, so it "
    "is not scored. Do not add, remove or edit suppressions, and do not change the Hangar "
    "policy, to move the score.",
    Determination.not_applicable: "This check does not apply to this repository (see the "
    "applicability evidence), so it is not scored and there is nothing to fix. Do not add "
    "files or settings only to make it apply, and do not change Hangar's applicability "
    "overrides — only the operator does that.",
}


def _missing_caps(connection: ProviderConnection, check_id: str) -> list[str]:
    check = CATALOG[check_id]
    needed = check.required_capabilities.get(check.tier, [])
    return sorted(c.value for c in needed if c not in connection.granted_capabilities)


def _deep_link(connection: ProviderConnection, repo: Repo, check_id: str) -> str | None:
    from hangar.persistence.crypto import CredentialMissingError
    from hangar.providers.registry import provider_for

    try:
        return provider_for(connection).deep_link(connection, repo, check_id)
    except (CredentialMissingError, ValueError):
        return None


async def fix_plan(
    session: AsyncSession,
    principal: AgentPrincipal,
    connection_id: str,
    repo_id: str,
    check_id: str,
    evaluation: str,
) -> FixPlan:
    from hangar.providers.inventory import observations_by_provider

    ctx = await load_repo_context(session, principal, connection_id, repo_id)
    check = CATALOG.get(check_id)
    row = next((c for c in ctx.checks if c["id"] == check_id), None)
    if check is None or row is None:
        raise agent_http_error(
            404,
            AgentErrorCode.check_not_in_policy,
            f"'{check_id[:64]}' is not an enabled check in Hangar's policy.",
            "Use a check_id returned by hangar_list_findings.",
        )
    ev = evaluation_id(ctx)
    if evaluation != ev:
        raise stale_evaluation(ev)

    connection, repo = ctx.connection, ctx.repo
    finding = _finding(row)
    det = finding.determination
    obs = observations_by_provider().get(connection.provider_type, {}).get(check_id)
    entry = ctx.policy.entry(check_id)
    native_kind = kind_for_tier(check.tier)
    effective_kind = finding.kind
    content_change = check.tier is RemediationTier.pr
    branch = repo.default_branch

    rule = f"{check.label}."
    target = ctx.policy.target(check_id)
    if check.has_target and target is not None:
        rule += f" Policy target: {target}."
    if check.evidence_pass:
        rule += f" A pass means: {check.evidence_pass}."
    if check.evidence_fail:
        rule += f" Hangar reports a failure as: {check.evidence_fail}."

    prerequisites: list[str] = []
    suggested: list[str] = []
    validation: list[str] = []
    deep_link = None
    if content_change:
        handoff = Handoff(
            to_operator=False,
            reason="A content change in the repository; make it in your own authorized "
            "checkout and submit it as a pull request for human review.",
            side_effects="A branch and a pull request in the repository. Nothing changes on "
            f"'{branch}' until a maintainer merges it.",
            deep_link_url=None,
        )
        prerequisites += [
            f"An authorized checkout of '{repo.id}' and permission to push a branch (never "
            f"push to '{branch}' directly).",
            f"The fix only counts once it is on the default branch '{branch}'.",
        ]
        suggested += [
            "Inspect the checkout where the provider looks"
            + (f": {obs.observation}" if obs else "")
            + ".",
            f"Make the smallest change that satisfies the rule: {rule}",
            "Do not invent facts the change must state (owners, contacts, reporting channels, "
            "licences); ask a maintainer to confirm them.",
            f"Commit on a new branch and open one pull request against '{branch}' for review.",
            "Do not edit .hangar.json or the Hangar policy to change this result.",
        ]
        if check.doc_url:
            suggested.append(f"Reference: {check.doc_url}")
    else:
        deep_link = _deep_link(connection, repo, check_id)
        if effective_kind is RemediationKind.settings_patch:
            reason = (
                "A repository setting, not a file. Only the operator applies it, from "
                "Hangar's repo page (Enable) or the provider's settings."
            )
            effects = "Changes a live repository setting immediately; no pull request."
        elif effective_kind is RemediationKind.deep_link:
            reason = (
                "Configured in the provider's UI, outside the repository's files; the "
                "operator does it there."
            )
            effects = "Changes provider configuration directly; no pull request."
        else:
            reason = (
                "Hangar reports this check only: it has no automated or linked "
                "remediation on this connection. The operator decides what to do."
            )
            effects = "None from Hangar."
        handoff = Handoff(
            to_operator=True, reason=reason, side_effects=effects, deep_link_url=deep_link
        )
        suggested.append(
            "Tell the operator which setting to change and why; do not change "
            "repository files to work around it."
        )
    if det is Determination.unknown and finding.unknown_reason is UnknownReason.missing_permission:
        prerequisites.append(
            "Hangar cannot read this check on this connection (missing permission). The "
            "operator must grant it; until then verification stays unknown."
        )
    if det in _STATE_GUIDANCE:
        suggested.insert(0, _STATE_GUIDANCE[det])
    if det is Determination.not_applicable:
        # Nothing to change (spec 018): the guidance is the whole plan, and only the operator
        # can say the check applies after all.
        prerequisites = []
        suggested = [_STATE_GUIDANCE[det]]
        handoff = Handoff(
            to_operator=True,
            reason="The check does not apply to this repository. Only the operator can "
            "override that, from Hangar's repo page, with a stated reason.",
            side_effects="None from Hangar.",
            deep_link_url=None,
        )
    validation += [
        "Run the project's own checks locally and report them separately; local results do "
        "not establish compliance.",
        f"After the change reaches '{branch}', call hangar_verify_fix with "
        f"check_ids=['{check_id}'].",
        "Only a verified_pass from that fresh read counts. Then call hangar_list_findings for "
        "the remaining failures.",
    ]
    if not content_change:
        validation[1] = (
            f"After the operator applies the change, call hangar_verify_fix with "
            f"check_ids=['{check_id}']."
        )

    plan_revision, plan_revision_reason = observed_revision(repo, connection)
    # Spec 012: a fix:pr token gets the exact previewed change and an approval binding;
    # anyone else gets null with the reason (no provider read happens for them).
    from hangar.services.agent_fix_pr import bind_plan

    binding = await bind_plan(session, principal, ctx, check_id, det, effective_kind, ev)
    return FixPlan(
        evaluation_id=ev,
        connection_id=connection_id,
        repo_id=repo_id,
        simulated=connection.is_demo,
        check=CheckRef(id=check.id, label=check.label, group=check.group, doc_url=check.doc_url),
        kind=effective_kind,
        observed=PlanObserved(
            determination=det,
            unknown_reason=finding.unknown_reason,
            evidence=finding.evidence,
            provider_observation=obs.observation if obs else None,
            provider_fallback=obs.fallback if obs else None,
            provider_evaluates=obs.evaluated if obs else None,
            open_pr_url=finding.open_pr_url,
            evaluated_at=_freshness(repo).evaluated_at,
            observed_revision=plan_revision,
            observed_revision_unavailable_reason=plan_revision_reason,
        ),
        expected_rule=rule,
        effective_policy=EffectivePolicy(
            enabled=entry.enabled if entry else False,
            severity=entry.severity.value if entry else "medium",
            params=dict(entry.params) if entry else {},
        ),
        override=PlanOverride(
            suppressed=det is Determination.suppressed,
            untrusted_reason=finding.untrusted_suppression_reason,
        ),
        provider_constraints=ProviderConstraints(
            native_kind=native_kind,
            effective_kind=effective_kind,
            read_only_connection=not connection.writes,
            missing_capabilities=_missing_caps(connection, check_id),
        ),
        handoff=handoff,
        prerequisites=prerequisites,
        suggested_steps=suggested,
        validation_steps=validation,
        plan_id=binding.plan_id,
        plan_id_unavailable_reason=None if binding.plan_id else binding.plan_reason,
        plan_expires_at=binding.expires_at,
        diff_preview=binding.diff_preview,
        diff_preview_unavailable_reason=None if binding.diff_preview else binding.diff_reason,
        proposed_change=binding.proposed_change,
    )
