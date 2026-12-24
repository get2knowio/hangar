"""Provider-neutral domain model (Constitution I).

These types speak PRD vocabulary only — *connection*, *repo*, *check*, *finding*,
*remediation*, *capability* — and never branch on a platform. Adapters in
``hangar.providers`` translate platform specifics into these shapes; the domain,
services and API are written against them so adding Gitea is a new adapter, not a
core change. Persistence ORM rows (``hangar.persistence.models``) mirror a subset of
these and convert to/from them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, model_validator


# --------------------------------------------------------------------------- enums
class Capability(StrEnum):
    """Provider-declared ability a Check references to resolve its tier (FR-010)."""

    read_settings = "read_settings"
    read_files = "read_files"
    read_alerts = "read_alerts"
    read_org_policy = "read_org_policy"
    write_settings = "write_settings"
    open_pull_request = "open_pull_request"
    deep_link = "deep_link"
    subscribe_webhooks = "subscribe_webhooks"


class RemediationTier(StrEnum):
    patch = "patch"  # scoped settings PATCH
    pr = "pr"  # config change delivered as a PR (never push)
    link = "link"  # deep-link to the provider UI
    report = "report"  # surface only


# Canonical tier → UI badge label (single source of truth; matches the prototype).
TIER_LABELS: dict[RemediationTier, str] = {
    RemediationTier.patch: "API",
    RemediationTier.pr: "API · PR",
    RemediationTier.link: "Deep-link",
    RemediationTier.report: "Report",
}


def tier_label(tier: RemediationTier) -> str:
    return TIER_LABELS[tier]


class RemediationKind(StrEnum):
    report = "report"
    deep_link = "deep_link"
    settings_patch = "settings_patch"
    config_pr = "config_pr"


# Canonical effective-tier → remediation-kind map (single source of truth, used by the
# remediation service, the remediate endpoint, and the repo-detail presenter).
_TIER_TO_KIND: dict[RemediationTier, RemediationKind] = {
    RemediationTier.patch: RemediationKind.settings_patch,
    RemediationTier.pr: RemediationKind.config_pr,
    RemediationTier.link: RemediationKind.deep_link,
    RemediationTier.report: RemediationKind.report,
}


def kind_for_tier(tier: RemediationTier) -> RemediationKind:
    return _TIER_TO_KIND[tier]


class RemediationState(StrEnum):
    """Where one correction stands (spec 009 lifecycle).

    Only ``working`` and ``pr_open`` are in-flight overlays; ``fixed`` is the demo
    simulator's recorded fix and is honoured as ``remediated`` ONLY on a demo connection.
    ``merged``, ``pr_closed``, ``applied`` and ``verified`` record provider evidence and never
    overlay a finding: on a live connection a pass comes only from a fresh provider read.
    """

    working = "working"
    pr_open = "pr_open"
    fixed = "fixed"
    deep_link = "deep_link"
    merged = "merged"  # provider reports the PR merged; verification is separate
    pr_closed = "pr_closed"  # provider reports the PR closed without merging
    applied = "applied"  # a settings write was accepted and read back; not yet verified
    verified = "verified"  # merge/apply evidence AND a fresh evaluation that passes


class PrState(StrEnum):
    """A pull request's state as the provider reported it (merge evidence, spec 009)."""

    open = "open"
    merged = "merged"
    closed = "closed"  # closed without merging


class VerificationStatus(StrEnum):
    """Result of the fresh evaluation that follows merge/apply evidence (spec 009)."""

    verified_pass = "verified_pass"
    still_failing = "still_failing"
    unknown = "unknown"
    suppressed = "suppressed"
    unavailable = "unavailable"  # the fresh read could not be made (provider down, no snapshot)
    # The check does not apply to the repository (spec 018): nothing to verify, never a pass.
    not_applicable = "not_applicable"


class AuditOutcome(StrEnum):
    """Structured outcome of one audited remediation event (spec 009 FR-011)."""

    pr_opened = "pr_opened"
    pr_reused = "pr_reused"
    settings_applied = "settings_applied"
    partial = "partial"
    failed = "failed"
    pr_open = "pr_open"
    pr_merged = "pr_merged"
    pr_closed = "pr_closed"
    verified = "verified"
    not_verified = "not_verified"
    verification_unavailable = "verification_unavailable"
    provider_unavailable = "provider_unavailable"
    deep_link = "deep_link"
    reported = "reported"
    simulated = "simulated"


class BulkRunStatus(StrEnum):
    """Where one bulk remediation run stands (spec 011)."""

    planned = "planned"  # previewed and frozen; awaiting the operator's confirmation
    running = "running"
    cancelling = "cancelling"  # cancel requested; the in-flight target is finishing
    completed = "completed"  # every included target is terminal (some may have failed)
    cancelled = "cancelled"
    interrupted = "interrupted"  # the executing process went away; resume is explicit


class BulkTargetState(StrEnum):
    """One target of a bulk run (spec 011). ``excluded`` is decided at plan time."""

    excluded = "excluded"
    pending = "pending"
    running = "running"
    succeeded = "succeeded"
    skipped = "skipped"  # revalidation stopped it; nothing was written
    failed = "failed"  # retryable
    cancelled = "cancelled"


class ExclusionReason(StrEnum):
    """Why a repo in a bulk plan's scope is not a target (spec 011 D3)."""

    suppressed = "suppressed"
    not_failing = "not_failing"
    in_flight = "in_flight"
    read_only = "read_only"
    pr_already_open = "pr_already_open"
    credential_unavailable = "credential_unavailable"
    credential_rejected = "credential_rejected"  # the provider refused the credential (#256)
    preview_failed = "preview_failed"
    quota_reserve = "quota_reserve"
    not_found = "not_found"
    over_limit = "over_limit"
    not_applicable = "not_applicable"  # the check does not apply to the repo (spec 018)


class BulkOutcome(StrEnum):
    """What happened to one bulk target at execution (spec 011 D5)."""

    pr_opened = "pr_opened"
    pr_reused = "pr_reused"
    pr_already_open = "pr_already_open"
    in_flight = "in_flight"
    settings_applied = "settings_applied"
    simulated = "simulated"
    partial = "partial"
    plan_changed = "plan_changed"
    content_unsafe = "content_unsafe"
    read_only = "read_only"
    permission_revoked = "permission_revoked"
    permission_denied = "permission_denied"
    finding_resolved = "finding_resolved"
    suppressed = "suppressed"
    connection_removed = "connection_removed"
    repo_removed = "repo_removed"
    credential_unavailable = "credential_unavailable"
    credential_rejected = "credential_rejected"  # the provider refused the credential (#256)
    rate_limited = "rate_limited"
    quota_reserve = "quota_reserve"
    timeout = "timeout"
    provider_error = "provider_error"
    interrupted = "interrupted"
    cancelled = "cancelled"
    error = "error"
    # Execution-time revalidation found the check no longer applies to the repo (spec 018).
    not_applicable = "not_applicable"


class FindingStatus(StrEnum):
    """Effective status incl. remediation overlay (FR-005, FR-005a; prototype ``effStatus``)."""

    passing = "pass"
    fail = "fail"
    unknown = "unknown"
    pending = "pending"  # a Hangar-authored PR is open for this finding
    working = "working"  # correction submitting
    suppressed = "suppressed"  # opted out for this repo via .hangar.json — not scored
    # The check does not apply to this kind of repository (spec 018) — not scored, never a pass.
    not_applicable = "not_applicable"


class UnknownReason(StrEnum):
    """Why a check is ``unknown`` — each has its own evidence text (honest state)."""

    missing_permission = "missing_permission"  # capability not granted, or the read was refused
    unavailable = "unavailable"  # the platform has no equivalent feature
    undeterminable = "undeterminable"  # the read succeeded but cannot decide the check
    not_evaluated = "not_evaluated"  # no detector reported this check
    # Whether the check applies could not be determined: the repository fact its rule rests
    # on was unreadable (spec 018). The check stays applicable and in the denominator.
    applicability_undetermined = "applicability_undetermined"
    # An operator override says the check applies, but the repository's facts say it has no
    # subject for the check to inspect (e.g. ``pinned_deps`` forced on a repo with no
    # Dockerfile): nothing was there to verify, so no pass is shown (spec 018, Constitution VIII).
    override_without_subject = "override_without_subject"


class Determination(StrEnum):
    """What a finding's status rests on — distinct from the display ``FindingStatus``.

    ``remediated`` is a fix Hangar recorded (remediation overlay) that no provider read has
    confirmed yet; it is never presented as a ``verified_pass``.
    """

    verified_pass = "verified_pass"
    remediated = "remediated"
    pending = "pending"
    working = "working"
    fail = "fail"
    unknown = "unknown"
    suppressed = "suppressed"
    # The check does not apply to this repository (spec 018): derived from the repository's
    # facts or set by an operator override. In neither numerator nor denominator; never a pass.
    not_applicable = "not_applicable"


_DETERMINATION_STATUS: dict[Determination, FindingStatus] = {
    Determination.verified_pass: FindingStatus.passing,
    Determination.remediated: FindingStatus.passing,
    Determination.pending: FindingStatus.pending,
    Determination.working: FindingStatus.working,
    Determination.fail: FindingStatus.fail,
    Determination.unknown: FindingStatus.unknown,
    Determination.suppressed: FindingStatus.suppressed,
    Determination.not_applicable: FindingStatus.not_applicable,
}


def status_for(determination: Determination) -> FindingStatus:
    return _DETERMINATION_STATUS[determination]


class UnmeasuredReason(StrEnum):
    """Why a score is ``null`` rather than a percentage (never a misleading 100 or 0)."""

    no_enabled_checks = "no_enabled_checks"
    all_suppressed = "all_suppressed"
    # Every scored check is suppressed or does not apply, at least one not applicable (spec 018).
    none_applicable = "none_applicable"
    nothing_determined = "nothing_determined"
    # A snapshot stored before spec 004 recorded what it evaluated: its passes are unknown
    # until the next sync, so scoring it from its recorded fails alone would read as ~0%.
    awaiting_evaluation = "awaiting_evaluation"
    no_repos = "no_repos"
    no_measured_repos = "no_measured_repos"


class CheckState(StrEnum):
    """Where a catalog check stands in a policy (issue #263).

    ``enabled`` checks are scored; ``disabled`` checks are neither evaluated into a score nor
    shown as findings; ``preview`` checks are evaluated and their findings shown — failures
    included (Constitution VIII) — but are in neither the numerator nor the denominator until
    an operator accepts them into the score at some scope (Constitution II). A catalog check
    with no entry in the stored policy is ``preview``: it was added to the catalog after the
    policy was last reviewed, so it is neither silently scored nor silently hidden.
    """

    enabled = "enabled"
    disabled = "disabled"
    preview = "preview"


class AcceptanceScope(StrEnum):
    """Where a preview check is accepted into the score (issue #263)."""

    install = "install"  # every policy; moves the policy's catalog version forward
    policy = "policy"  # one named policy
    repo = "repo"  # individual repos, e.g. to pilot a check before the rest of the fleet


class CIStatus(StrEnum):
    passing = "pass"
    fail = "fail"
    none = "none"


class Tone(StrEnum):
    passing = "pass"
    warn = "warn"
    fail = "fail"
    unknown = "unknown"
    neutral = "neutral"


class Severity(StrEnum):
    low = "low"
    medium = "medium"
    high = "high"


# ------------------------------------------------------------ applicability (spec 018)
class RepoTrait(StrEnum):
    """A provider-neutral fact about one repository, derived by the adapters from reads the
    sync already makes (spec 018). A catalog check's applicability rule names these; the
    domain says what each fact means, an adapter says how it was observed (Constitution I)."""

    has_dockerfile = "has_dockerfile"
    has_workflows = "has_workflows"
    publishes_releases = "publishes_releases"
    package_manifest = "package_manifest"
    org_owned = "org_owned"
    public = "public"


@dataclass(frozen=True, slots=True)
class TraitInfo:
    label: str
    description: str


# The one place a fact's words live: the API sends them, the frontend renders them.
TRAITS: dict[RepoTrait, TraitInfo] = {
    RepoTrait.has_dockerfile: TraitInfo(
        "Has a Dockerfile",
        "A Dockerfile at the repository root at the observed revision",
    ),
    RepoTrait.has_workflows: TraitInfo(
        "Has CI workflows",
        "At least one workflow file in the provider's workflow directory",
    ),
    RepoTrait.publishes_releases: TraitInfo(
        "Publishes releases",
        "The provider reports at least one published release",
    ),
    RepoTrait.package_manifest: TraitInfo(
        "Has a package manifest",
        "A root package.json, pyproject.toml, Cargo.toml, go.mod, Gemfile, composer.json or "
        "Pipfile — the ecosystems whose lockfile Hangar recognises",
    ),
    RepoTrait.org_owned: TraitInfo(
        "Owned by an organization",
        "The repository's owner is an organization, not a user account",
    ),
    RepoTrait.public: TraitInfo(
        "Public repository",
        "The provider reports the repository as public (not private or internal)",
    ),
}


class TraitObservation(BaseModel):
    """One repository fact as observed at the last sync: yes / no / undetermined (``None``).

    ``value`` is never ``False`` because a read was refused, failed or truncated: such a fact
    is undetermined, with ``reason`` saying why (Constitution VIII)."""

    value: bool | None = None
    evidence: str = ""
    reason: UnknownReason | None = None


class OverrideEffect(StrEnum):
    """What an operator's applies override does on a repository the rule leaves out (data)."""

    # The override decides that the check counts; whether the check then has anything to
    # inspect there is the rule's to say, per check.

    # The rule's facts name what the check inspects (a Dockerfile, a workflow, a release, an
    # organization). Where they say it is absent, a pass is vacuous → ``override_without_subject``
    # (undetermined → ``applicability_undetermined``); a recorded fail or unknown stands.
    withhold_vacuous_pass = "withhold_vacuous_pass"
    # The facts only scope the check (a paid add-on left off a private repository): the subject
    # is still there, so the detector's own result stands, as on any repository.
    evaluate = "evaluate"
    # The feature does not exist where the rule leaves the repository out (private vulnerability
    # reporting on a private repository): the override cannot supply it, so the finding is
    # ``override_without_subject`` whatever the detector said — never a fail with a fix that
    # cannot run.
    no_subject = "no_subject"


class ApplicabilityRule(BaseModel):
    """Which repositories a catalog check applies to: any one named fact being true (data)."""

    any_of: list[RepoTrait] = Field(min_length=1)
    description: str
    override_effect: OverrideEffect = OverrideEffect.withhold_vacuous_pass


class ApplicabilityDecision(StrEnum):
    applies = "applies"
    not_applicable = "not_applicable"
    undetermined = "undetermined"


class ApplicabilitySource(StrEnum):
    universal = "universal"  # the check has no rule: it applies to every repository
    derived = "derived"  # decided from the repository's recorded facts
    operator = "operator"  # decided by an operator override


class ApplicabilityOverride(BaseModel):
    """An operator's per-(connection, repo, check) applicability decision, with its reason."""

    decision: Literal["applies", "not_applicable"]
    reason: str
    by: str
    at: datetime


class Applicability(BaseModel):
    """Whether one check applies to one repository, why, and on what evidence. Computed at
    read time from the snapshot's facts and the stored overrides — never stored."""

    decision: ApplicabilityDecision
    source: ApplicabilitySource
    evidence: str = ""
    reason: UnknownReason | None = None
    rule: ApplicabilityRule | None = None
    override: ApplicabilityOverride | None = None


# ---------------------------------------------------------------------- catalog
class Check(BaseModel):
    """A declarative best-practice rule — data, not UI (Constitution IV, FR-008)."""

    id: str
    label: str
    group: str
    tier: RemediationTier
    required_capabilities: dict[RemediationTier, list[Capability]] = Field(default_factory=dict)
    has_target: bool = False
    default_target: int | None = None
    evidence_fail: str = ""
    # Evidence shown when the check passes; empty → the generic "Detected". Data, so a check
    # can say exactly what a pass does (and does not) establish.
    evidence_pass: str = ""
    # Canonical reference explaining the rule (the tool/spec/docs it validates). Surfaced as a
    # deep-link on the catalog & policy page. None when the rule has no external reference (a
    # Hangar-specific concept). This is the single source of truth — the README mirrors it, and
    # a test (tests/unit/test_catalog_doc_urls.py) fails if the two drift.
    doc_url: str | None = None
    # The catalog version this check was introduced in (issue #263). A policy reviewed against
    # an older catalog version has no entry for it, so the check starts in ``preview`` there.
    introduced_in: int = 1
    # Which repositories the check applies to (spec 018). ``None`` = every repository. A check
    # that does not apply to a repo is ``not_applicable`` there: in neither the numerator nor
    # the denominator, never a pass.
    applies_when: ApplicabilityRule | None = None

    def tier_for(self, granted: set[Capability]) -> RemediationTier:
        """Resolve the effective tier for a connection's granted capabilities (FR-010).

        Write tiers degrade to deep-link, then report, when capabilities are missing.
        """
        order = [self.tier, RemediationTier.link, RemediationTier.report]
        for tier in order:
            needed = self.required_capabilities.get(tier, [])
            if all(cap in granted for cap in needed):
                return tier
        return RemediationTier.report


# --------------------------------------------------------------------- policy
class PolicyEntry(BaseModel):
    check_id: str
    enabled: bool = True
    params: dict[str, int | str | bool] = Field(default_factory=dict)
    severity: Severity = Severity.medium


class Policy(BaseModel):
    """Single editable fleet-wide policy at MVP (FR-019); multi-policy future-proofed (FR-020)."""

    id: str = "default"
    name: str = "Fleet baseline"
    entries: list[PolicyEntry] = Field(default_factory=list)
    # The catalog version this policy was last reviewed/accepted against (issue #263). A policy
    # stored before the field existed reads as 1, the first versioned catalog.
    catalog_version: int = 1

    def entry(self, check_id: str) -> PolicyEntry | None:
        return next((e for e in self.entries if e.check_id == check_id), None)

    def state(self, check_id: str) -> CheckState:
        """``enabled`` / ``disabled`` from the stored entry; no entry → ``preview`` (#263)."""
        e = self.entry(check_id)
        if e is None:
            return CheckState.preview
        return CheckState.enabled if e.enabled else CheckState.disabled

    def is_enabled(self, check_id: str) -> bool:
        """Whether the check is SCORED by this policy. A preview check (no entry) is not."""
        return self.state(check_id) is CheckState.enabled

    def target(self, check_id: str) -> int | None:
        e = self.entry(check_id)
        if e and "target" in e.params:
            return int(e.params["target"])
        return None


# ----------------------------------------------------------------- connections
class ProviderConnection(BaseModel):
    """A configured provider instance — the unit of attribution (FR-021–FR-026)."""

    id: str
    label: str
    provider_type: str  # "github" | "gitea"
    scope: str
    auth_mode: str
    granted_capabilities: set[Capability] = Field(default_factory=set)
    # The last SUCCESSFUL observation of the connection (spec 006 FR-002): the finish time of
    # the latest attempt with outcome ``ok``. Never advanced by a failed or partial attempt.
    last_sync_at: datetime | None = None
    # The latest attempt whatever its outcome, and its structured summary (SyncAttempt dict).
    last_attempt_at: datetime | None = None
    last_attempt: dict | None = None
    has_credential: bool = False  # True when a real provider credential is stored
    # A seeded demo fixture (spec 003, #205): served ONLY by the offline simulator and never
    # given a live credential. A live connection (is_demo False) must carry a credential.
    is_demo: bool = False
    # The provider's browser-visible host for this connection — an OPAQUE string the core
    # never interprets. github.com by default; an enterprise connection overrides it
    # (e.g. https://ghe.example.com for GHES, https://acme.ghe.com for GHEC data residency).
    # The adapter (provider seam) derives the API host and UI URLs from it; the domain only
    # carries it, so multi-host support adds no platform branch to the core (Constitution I).
    base_url: str = "https://github.com"
    # The org/user that owns this connection's repos — a first-class, persisted field used
    # to build provider API paths. Defaults to the label suffix when not set explicitly, so
    # a label that doesn't follow the "prefix:owner" convention can still be addressed.
    owner: str = ""
    # GitHub App config (non-secret): the App id and the installation id this
    # connection authenticates as. None for PAT/token connections.
    app_id: str | None = None
    installation_id: int | None = None
    # Optional per-connection repo allowlist. ``None`` means "watch every repo the
    # credential can see" (the default); a list restricts the fleet to exactly those repo
    # names. Sync only interrogates allowlisted repos and prunes any that fall outside it,
    # so this both scopes the dashboard and bounds GitHub API/quota spend.
    repo_allowlist: list[str] | None = None
    # Decrypted secret material, attached in-memory only for live provider calls:
    # the App private-key PEM for App connections, or the access token for PAT/Gitea.
    # Excluded from serialization and repr so it never lands in a response or a log.
    token: str | None = Field(default=None, exclude=True, repr=False)

    @model_validator(mode="after")
    def _default_owner(self) -> ProviderConnection:
        if not self.owner:
            self.owner = self.label.split(":")[-1]
        return self

    @property
    def writes(self) -> bool:
        return (
            Capability.write_settings in self.granted_capabilities
            or Capability.open_pull_request in self.granted_capabilities
        )


# ----------------------------------------------------------------------- repo
class AlertCounts(BaseModel):
    critical: int = 0
    high: int = 0
    moderate: int = 0
    low: int = 0

    @property
    def total(self) -> int:
        return self.critical + self.high + self.moderate + self.low


class PullRequestSummary(BaseModel):
    """A real open pull request, captured by the poller into the cached snapshot so the
    repo-detail read can show actual PRs without a live provider call (Constitution VI)."""

    title: str = ""
    number: int | None = None
    url: str | None = None
    kind: str = "human"  # "dependabot" | "renovate" | "human" — the PR's real author
    created_at: str | None = None  # ISO timestamp; display age is derived at render
    draft: bool = False


class PrMark(BaseModel):
    """What Hangar knows about one PR, for ordering webhook deliveries (spec 006 FR-020).

    ``at`` is the provider's time for the PR's latest known change (its ``updated_at``), so
    a duplicate or older delivery can be recognized and ignored.
    """

    open: bool = True
    bot: bool = False
    at: datetime | None = None


class SyncOutcome(StrEnum):
    """How a connection's sync attempt ended (spec 006 FR-001)."""

    ok = "ok"  # authoritative listing and every attempted repo observed
    partial = "partial"  # something observed, something not (or the listing was partial)
    failed = "failed"  # nothing observed (discovery or credential failed)


class SyncReason(StrEnum):
    """The most severe cause of a non-``ok`` attempt."""

    provider_error = "provider_error"
    rate_limited = "rate_limited"
    credential_unavailable = "credential_unavailable"
    # The provider rejected the stored credential (401, or a refused App token mint):
    # expired, revoked or uninstalled — reconnect or replace it (spec 013).
    credential_rejected = "credential_rejected"
    listing_incomplete = "listing_incomplete"
    repo_errors = "repo_errors"


class SyncErrorCode(StrEnum):
    """Why a repo's latest sync attempt did not observe it (spec 006 FR-003)."""

    inaccessible = "inaccessible"  # its own resource answered 404/403 although listed
    error = "error"  # transport error, 5xx or another failure
    rate_limited = "rate_limited"  # the provider refused for quota


class Repo(BaseModel):
    """A watched repository with a normalized snapshot (FR-001, FR-034)."""

    id: str
    connection_id: str
    description: str = ""
    default_branch: str = "main"
    open_prs: int = 0
    # Open PRs authored by a recognized dependency-update bot (Dependabot or Renovate).
    bot_prs: int = 0
    ci_status: CIStatus = CIStatus.none
    alerts: AlertCounts = Field(default_factory=AlertCounts)
    release_pending_days: int | None = None
    fails: list[str] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    # Check ids the provider's detector evaluated in this interrogation. A check is a pass
    # only when it is evaluated and neither failed nor unknown — never by omission (#204).
    # ``None`` = a snapshot stored before this field existed: nothing counts as evaluated.
    evaluated: list[str] | None = None
    # check_id -> why it is unknown. A missing entry reads as ``undeterminable``.
    unknown_reasons: dict[str, UnknownReason] = Field(default_factory=dict)
    # check_id -> reason, from the repo's committed .hangar.json. A suppressed check opts
    # out of scoring for this repo (neither pass nor fail); shown honestly as "suppressed",
    # never a fabricated pass (Constitution VIII). Empty when no config / unreadable.
    suppressions: dict[str, str] = Field(default_factory=dict)
    # SPDX id of the detected license (e.g. "MIT", "Apache-2.0") when the license check
    # passes; None when absent or unidentifiable (GitHub "NOASSERTION"). Used to enrich the
    # license finding's evidence ("MIT" rather than a generic "Detected").
    license_spdx: str | None = None
    # The most-recent open PRs (capped), captured by the poller for the activity strip.
    pull_requests: list[PullRequestSummary] = Field(default_factory=list)
    # Last successful observation (a fresh read or a revalidated 304) — spec 006 FR-003.
    last_evaluated_at: datetime | None = None
    # Every open PR the poll read, keyed by number (str), for ordering webhook deliveries.
    # Empty when the adapter does not report it; then PR deliveries are not applied.
    pr_marks: dict[str, PrMark] = Field(default_factory=dict)
    # Freshness bookkeeping written by the poller (spec 006): when it last tried this repo,
    # why that attempt failed (None after a successful observation), and the provider's
    # stable repo id from discovery (rename matching).
    last_attempt_at: datetime | None = None
    sync_error: SyncErrorCode | None = None
    provider_repo_id: str | None = None
    # The default-branch head commit this snapshot's file and content checks were read at
    # (issue #222). None when the adapter could not determine it (an empty repository, an
    # unreadable branch, a provider that does not report revisions) — never a guessed value.
    observed_revision: str | None = None
    # True when a webhook delivery changed a determination after the last full read, which
    # therefore no longer names one evaluated revision (``observed_revision`` was cleared).
    revision_superseded: bool = False
    # Preview checks this repo opted into its own score (issue #263, per-repo acceptance).
    # Only a check the policy leaves in ``preview`` is affected: an enabled check is scored
    # anyway and a disabled one stays out. Written by the acceptance endpoints, never by sync.
    accepted_checks: list[str] = Field(default_factory=list)
    # check_id -> what the detector found, for checks whose evidence is specific to the repo
    # (e.g. which badge is out of order). Shown as the finding's evidence; empty when none.
    check_details: dict[str, str] = Field(default_factory=dict)
    # Repository facts the adapter observed at this snapshot (spec 018), replaced on every full
    # observation. ``None`` = a snapshot stored before facts were recorded: its applicability
    # cannot be decided, so its score awaits the next sync.
    traits: dict[RepoTrait, TraitObservation] | None = None
    # check_id -> an operator's applicability override (spec 018). Written only by the override
    # endpoints, never by sync; connection-scoped through the row's composite key.
    applicability_overrides: dict[str, ApplicabilityOverride] = Field(default_factory=dict)


# ---------------------------------------------------------------------- scores
class ScoreBreakdown(BaseModel):
    """How a repo's hygiene figure is made (numerator ÷ denominator, plus coverage)."""

    enabled: int = 0
    suppressed: int = 0
    denominator: int = 0
    numerator: int = 0
    verified_pass: int = 0
    remediated: int = 0
    pending: int = 0
    working: int = 0
    fail: int = 0
    unknown: int = 0
    unknown_by_reason: dict[str, int] = Field(default_factory=dict)
    coverage_pct: int | None = None
    measured: bool = False
    unmeasured_reason: UnmeasuredReason | None = None
    score_pct: int | None = None
    stale: bool = False
    # Preview checks (issue #263): evaluated and shown, but in neither the numerator nor the
    # denominator. ``preview`` counts them; ``preview_fail`` counts those that failed — never
    # reported as passes.
    preview: int = 0
    preview_fail: int = 0
    # Preview checks THIS repo accepted into its score, beyond the policy's scored set — so a
    # repo scored against a different set of checks than the install baseline says so.
    repo_accepted: list[str] = Field(default_factory=list)
    # Check applicability (spec 018): scored-set checks that do not apply to this repo, in
    # neither the numerator nor the denominator; their ids in catalog order; the ids whose
    # applicability an operator override decided (either direction); and preview checks that
    # do not apply (counted in neither ``preview`` nor ``preview_fail``).
    not_applicable: int = 0
    not_applicable_ids: list[str] = Field(default_factory=list)
    applicability_overrides: list[str] = Field(default_factory=list)
    preview_not_applicable: int = 0


# -------------------------------------------------------------------- findings
class Remediation(BaseModel):
    repo_id: str
    check_id: str
    kind: RemediationKind
    state: RemediationState
    pr_url: str | None = None
    pr_number: int | None = None
    idempotency_key: str | None = None


class Finding(BaseModel):
    repo_id: str
    check_id: str
    connection_id: str
    status: FindingStatus
    remediation_pending: bool = False
    evidence: str = ""
    open_pr_url: str | None = None


class AuditLogEntry(BaseModel):
    """Immutable record of one correction (FR-016) — append-only."""

    id: int | None = None
    timestamp: datetime
    connection_label: str  # denormalized: retained after connection removal
    actor: str  # always non-null (proxy identity or HANGAR_OPERATOR)
    repo_id: str
    check_label: str
    result: str
    pr_url: str | None = None
    # Spec 009: which check the entry is about and its structured outcome (None on rows
    # written before these existed).
    check_id: str | None = None
    outcome: AuditOutcome | None = None
