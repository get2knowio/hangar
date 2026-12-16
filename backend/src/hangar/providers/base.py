"""The ``RepoProvider`` interface — the only seam between the provider-neutral core
and a platform (Constitution I).

Every adapter implements three verbs:

* ``interrogate`` — read a repo into a normalized :class:`~hangar.domain.models.Repo`
  snapshot (read-only; never mutates).
* ``correct`` — apply a human-triggered remediation (settings PATCH or a PR — never
  a push/force-push, Constitution II).
* ``subscribe`` — register for provider events (webhooks) where supported.

An adapter also declares the :class:`~hangar.domain.models.Capability` set it can
offer; a *connection* holds the subset its granted scopes actually permit. Checks
reference capabilities, never platform branches.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, runtime_checkable

from hangar.domain.models import (
    Capability,
    ProviderConnection,
    PrState,
    RemediationKind,
    Repo,
    UnknownReason,
)

# Canonical provider-type → display name (single source of truth).
PROVIDER_NAMES = {"github": "GitHub", "gitea": "Gitea"}


@dataclass(slots=True)
class WebhookPullRequest:
    """The PR a delivery is about, in the activity strip's neutral shape (spec 006)."""

    number: int
    title: str = ""
    url: str | None = None
    kind: str = "human"  # pr_kind(): "dependabot" | "renovate" | "human"
    created_at: str | None = None
    draft: bool = False


@dataclass(slots=True)
class WebhookEvent:
    """A provider webhook normalized to the only shape the webhook service applies.

    The provider seam owns all platform-specific header/signature/payload parsing; the
    core only ever sees this neutral event (Constitution I).

    Deliveries can be duplicated, reordered or lost, so an event carries what is needed to
    apply it idempotently and in order (spec 006 FR-020/FR-021): the PR number and its
    resulting state rather than a +1/-1 delta, and ``event_at`` — the provider's own time for
    the change (the PR's or run's ``updated_at``). ``event_at`` is None when the payload has
    no orderable timestamp; such a delivery is never applied (the next poll reconciles).
    """

    repo_name: str
    ci_status: str | None = None  # "pass" | "fail" when a CI run concluded
    pr_number: int | None = None  # the PR a pull_request delivery is about
    pr_open: bool | None = None   # its state after this delivery (opened/reopened → True)
    pr_is_bot: bool = False       # authored by a dependency bot (Dependabot/Renovate)
    event_at: datetime | None = None
    pr: WebhookPullRequest | None = None


def provider_name(provider_type: str) -> str:
    return PROVIDER_NAMES.get(provider_type, provider_type.title())


@dataclass(frozen=True, slots=True)
class DiscoveredRepo:
    """One repo in a connection's scope as discovery saw it (spec 006 FR-010/FR-011).

    ``provider_id`` is the platform's stable repo id (survives a rename) as an opaque string,
    or None when the listing has none; ``archived`` repos leave the active fleet.
    """

    name: str
    provider_id: str | None = None
    archived: bool = False
    private: bool = False


@dataclass(slots=True)
class Discovery:
    """The result of listing a connection's repos.

    ``complete`` is True only when the listing is **authoritative**: every page was read
    (or revalidated unchanged) and the discovery cap was not reached. Nothing may be pruned
    from an incomplete listing (FR-012).
    """

    repos: list[DiscoveredRepo] = field(default_factory=list)
    complete: bool = False


class ProviderRateLimited(Exception):  # noqa: N818 - a condition, not a programming error
    """The provider refused for quota/rate-limit reasons (spec 006 FR-009).

    Raised by adapters instead of mapping the response to "forbidden", so an exhausted
    quota is never recorded as a check determination. ``retry_after_seconds`` is the
    provider's reset hint when it gave one.
    """

    def __init__(self, message: str, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class ProviderCredentialRejected(Exception):  # noqa: N818 - a condition, not a programming error
    """The provider refused the connection's credential itself (spec 013 FR-015).

    Raised by adapters when the provider answers 401 (bad, expired or revoked credential), or
    when a GitHub App installation token cannot be minted (the App was uninstalled, suspended
    or its key revoked). Distinct from a 403 on one resource, which stays "this resource is
    not readable" (``unknown``). The poller records it as ``credential_rejected`` and keeps
    the last good snapshots; nothing is simulated in their place.
    """


class RequestMeter:
    """Counts provider HTTP requests issued while it is active (spec 006 FR-024).

    Adapters call :func:`count_request` once per HTTP request they send, and
    :func:`count_not_modified` once per request the provider answered ``304 Not Modified``
    (a conditional revalidation; GitHub documents that these do not count against the primary
    rate limit). Not counted: a client library's own automatic retries of that request and
    GitHub App installation-token minting, which happen inside githubkit.
    """

    __slots__ = ("count", "not_modified")

    def __init__(self) -> None:
        self.count = 0
        self.not_modified = 0

    @property
    def quota_cost(self) -> int:
        """Requests that consumed quota: every request except the 304 revalidations."""
        return self.count - self.not_modified


_METER: contextvars.ContextVar[RequestMeter | None] = contextvars.ContextVar(
    "hangar_request_meter", default=None
)


def count_request(n: int = 1) -> None:
    """Record ``n`` provider requests on the active meter (no-op when none is active)."""
    meter = _METER.get()
    if meter is not None:
        meter.count += n


def count_not_modified(n: int = 1) -> None:
    """Record ``n`` requests answered 304 on the active meter (no-op when none is active)."""
    meter = _METER.get()
    if meter is not None:
        meter.not_modified += n


@dataclass(frozen=True, slots=True)
class QuotaState:
    """A connection's request quota as the provider last reported it (issue #226).

    ``limit`` is the hourly allowance and ``remaining`` what is left of it in the current
    window, which resets at ``reset_at``. Only an adapter whose provider reports these values
    returns one; Hangar never guesses a quota.
    """

    limit: int
    remaining: int
    reset_at: datetime | None = None


def quota_from_headers(headers: Mapping[str, str]) -> QuotaState | None:
    """Parse the ``X-RateLimit-Limit/-Remaining/-Reset`` headers, or None when absent.

    ``headers`` must be case-insensitive (``httpx.Headers``), as every client here returns.
    """
    from datetime import UTC

    try:
        limit = int(headers["x-ratelimit-limit"])
        remaining = int(headers["x-ratelimit-remaining"])
    except (KeyError, TypeError, ValueError):
        return None
    if limit <= 0 or remaining < 0:
        return None
    reset_at: datetime | None = None
    raw = headers.get("x-ratelimit-reset")
    if raw is not None:
        try:
            reset_at = datetime.fromtimestamp(int(raw), tz=UTC)
        except (TypeError, ValueError, OverflowError, OSError):
            reset_at = None
    return QuotaState(limit=limit, remaining=remaining, reset_at=reset_at)


@contextmanager
def metered() -> Iterator[RequestMeter]:
    """Activate a fresh :class:`RequestMeter` for the enclosed work."""
    meter = RequestMeter()
    token = _METER.set(meter)
    try:
        yield meter
    finally:
        _METER.reset(token)


@dataclass(slots=True)
class RepoListing:
    """A repo candidate for selection UIs (the repo picker): its ref plus neutral metadata.

    ``private`` reflects platform visibility; a provider that cannot determine it reports
    ``False`` (public) rather than guessing (honest-state, Constitution VIII).
    """

    name: str
    private: bool = False


@dataclass(frozen=True, slots=True)
class CheckObservation:
    """What one adapter reads to decide one catalog check — inventory data (spec 004).

    Each adapter declares one per catalog check (``OBSERVATIONS`` in its ``detection``
    module); ``docs/checks.md`` and the catalog API are rendered from these, and a test fails
    when an adapter omits a check. ``evaluated=False`` marks a check the adapter never
    decides (a platform gap or an unwired read), so it is always ``unknown`` there, and
    ``unknown_reason`` says which: ``unavailable`` (the platform has no such feature, so there
    is nothing to link to) or ``not_evaluated`` (readable in principle, not yet wired).
    """

    observation: str
    capability: Capability | None
    fallback: str
    evaluated: bool = True
    unknown_reason: UnknownReason | None = None


@dataclass(slots=True)
class CorrectionResult:
    """Outcome of a ``correct`` call."""

    applied: bool
    pr_url: str | None = None
    pr_number: int | None = None
    deep_link_url: str | None = None
    idempotent_hit: bool = False
    summary: str = ""
    # Spec 009: the review branch a PR was opened from, and — for a settings change — what
    # the provider read back after the write (setting -> True/False, None = unreadable).
    branch: str | None = None
    readback: dict[str, bool | None] | None = None
    # True when only part of a multi-step settings change took effect (or read back on).
    partial: bool = False
    # True when the write was reused rather than performed (an existing review branch whose
    # file was left as found — user edits preserved).
    reused_branch: bool = False


@dataclass(frozen=True, slots=True)
class SettingChange:
    """One provider setting a correction changes, as previewed before consent (spec 009)."""

    name: str
    label: str
    current: bool | None  # None when the current value could not be read
    proposed: bool


@dataclass(slots=True)
class CorrectionPlan:
    """The exact change a correction will make, shown before consent (spec 009 FR-006).

    Computed from provider content at ``base_revision`` (or simulated for a demo connection),
    never from local state. ``digest`` binds the operator's consent to this exact change.
    """

    check_id: str
    kind: RemediationKind
    simulated: bool = False
    path: str | None = None
    base_branch: str | None = None
    base_revision: str | None = None
    branch: str | None = None
    title: str | None = None
    body: str | None = None
    existing: bool = False  # the target file already exists on the base branch
    content: str | None = None
    diff: str | None = None
    settings: list[SettingChange] = field(default_factory=list)
    side_effects: list[str] = field(default_factory=list)
    deep_link_url: str | None = None
    # Retry/idempotency facts the preview discloses: an open Hangar PR that would be reused
    # (nothing written), or a review branch that already exists and would be reused as is.
    existing_pr_number: int | None = None
    existing_pr_url: str | None = None
    branch_exists: bool = False

    @property
    def digest(self) -> str:
        return plan_digest(self)


def plan_digest(plan: CorrectionPlan) -> str:
    """SHA-256 over every field that decides what is written (not the prose)."""
    import hashlib
    import json

    material = json.dumps(
        {
            "check": plan.check_id,
            "kind": plan.kind.value,
            "path": plan.path,
            "base": plan.base_branch,
            "revision": plan.base_revision,
            "branch": plan.branch,
            "content": plan.content,
            "settings": [[s.name, s.proposed] for s in plan.settings],
        },
        sort_keys=True,
    )
    return "sha256:" + hashlib.sha256(material.encode()).hexdigest()


class ContentUnsafe(Exception):  # noqa: N818 - a refusal, not a programming error
    """The existing file cannot be edited safely, so no PR is proposed (spec 009, #203)."""


@dataclass(frozen=True, slots=True)
class PullRequestStatus:
    """A Hangar PR as the provider reports it — merge evidence, never a check result."""

    number: int
    state: PrState
    merged_at: datetime | None = None
    merge_commit_sha: str | None = None
    url: str | None = None


@dataclass(slots=True)
class CorrectionRequest:
    repo: Repo
    check_id: str
    check_label: str
    kind: RemediationKind
    # The policy target for a parameterised check (e.g. cooldown days); None = check default.
    target: int | None = None
    # The plan the operator consented to; when given, the adapter writes exactly its content.
    plan: CorrectionPlan | None = None


@runtime_checkable
class RepoProvider(Protocol):
    """Provider adapter contract. Implemented by GitHub (MVP) and Gitea (deferred)."""

    provider_type: str
    # Default human label for a new connection's auth mode, supplied by the adapter so the
    # provider-neutral core never branches on the platform (Constitution I).
    default_auth_mode: str

    def declared_capabilities(self) -> set[Capability]:
        """The full capability set this adapter *can* offer."""
        ...

    async def interrogate(
        self, connection: ProviderConnection, repo_ref: str, *, previous: Repo | None = None
    ) -> Repo | None:
        """Read a repository into a normalized snapshot (read-only).

        ``previous`` is the last cached snapshot, if any. Returns None when the repo is
        unreadable or unchanged with nothing to carry forward, so the caller keeps the
        cached snapshot.
        """
        ...

    async def list_repos(self, connection: ProviderConnection) -> list[str]:
        """List repository refs in the connection's scope (auto-discovery, FR-034)."""
        ...

    async def discover_repos(self, connection: ProviderConnection) -> Discovery:
        """Discover the connection's repos with ids, archived flags and completeness.

        The poller's discovery (spec 006). Raises when the scope cannot be listed at all,
        and :class:`ProviderRateLimited` when quota is exhausted.
        """
        ...

    async def list_repo_listings(
        self, connection: ProviderConnection
    ) -> list[RepoListing]:
        """List repos in scope with neutral metadata (name + visibility) for selection UIs.

        Distinct from ``list_repos`` (which yields bare refs for the poller) so the repo
        picker can show per-repo visibility without the core learning any platform field.
        """
        ...

    async def correct(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionResult:
        """Apply a human-triggered correction. PR-first, idempotent (Constitution II)."""
        ...

    async def plan_correction(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionPlan:
        """Compute the exact change ``correct`` would make, without writing anything.

        Reads current provider content for content corrections (spec 009 FR-006). Raises
        :class:`ContentUnsafe` when an existing file cannot be edited safely.
        """
        ...

    async def pull_request_status(
        self, connection: ProviderConnection, repo: Repo, pr_number: int
    ) -> PullRequestStatus:
        """Read one PR's state from the provider (merge evidence for reconciliation)."""
        ...

    def deep_link(self, connection: ProviderConnection, repo: Repo, check_id: str) -> str:
        """Build a deep link into the provider UI for a finding."""
        ...

    def pr_url(self, connection: ProviderConnection, repo: Repo, pr_number: int | None) -> str:
        """Build the URL for a Hangar-opened pull request (provider-specific)."""
        ...

    async def subscribe(self, connection: ProviderConnection) -> None:
        """Register for provider events where supported (no-op otherwise)."""
        ...

    def verify_webhook(self, headers: Mapping[str, str], body: bytes, secret: str) -> bool:
        """Verify an inbound webhook's signature against ``secret`` (fail-closed)."""
        ...

    def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> WebhookEvent | None:
        """Parse a (already-verified) webhook into a normalized event, or None when the
        event type isn't actionable."""
        ...
