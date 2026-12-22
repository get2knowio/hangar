"""Per-connection sync poller (Constitution VI; FR-034–FR-038, SC-003/SC-009/SC-010; spec 006).

An APScheduler job polls each configured connection on a cadence, discovers its repos and
interrogates them through the provider adapter, writing normalized snapshots to the cache.
Newly discovered repos are evaluated on the next sync with zero per-repo setup (FR-034).

Honest freshness (spec 006): every attempt is recorded (``last_attempt_at`` + a structured
summary with outcome, reason, counts and provider requests) separately from the last
SUCCESS (``last_sync_at``, advanced only by an ``ok`` attempt). Per repo, the last attempt and
an error code are kept beside the last observation, from which coverage is derived.

Resilience: a provider outage, an unreadable credential or an exhausted quota leaves every
cached snapshot as it was; one repo's failure never touches the others. Reconciliation
(deleted, archived, renamed repos) runs only on an AUTHORITATIVE listing — never on a partial
one. Each cycle interrogates at most ``sync_repos_per_cycle`` repos, least recently attempted
first; one sync per connection runs at a time. Reads never trigger live calls (SC-010).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hangar.config import get_settings
from hangar.domain.models import SyncErrorCode, SyncOutcome, SyncReason
from hangar.persistence import repositories as repo
from hangar.persistence.crypto import CredentialEncryptionError, CredentialMissingError
from hangar.persistence.db import get_sessionmaker
from hangar.persistence.models import ConnectionRow, RepoRow, traits_to_json
from hangar.persistence.seed import backfill_demo_facts, seed_if_empty
from hangar.providers.base import (
    DiscoveredRepo,
    Discovery,
    ProviderCredentialRejected,
    ProviderRateLimited,
    QuotaState,
    RepoProvider,
    RequestMeter,
    metered,
)
from hangar.providers.registry import provider_for
from hangar.services.freshness import is_stale as _freshness_is_stale

if TYPE_CHECKING:
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from hangar.domain.models import ProviderConnection, Repo

log = structlog.get_logger(__name__)

# Per-connection failure backoff: when a connection's discovery fails (outage, auth, or an
# exhausted rate-limit budget), the scheduled poll skips it with exponentially growing
# delay instead of hammering it every cycle — capped so it always recovers within ~30 min.
# An operator-triggered manual refresh bypasses the skip (it calls sync_connection directly).
# When the provider names a later reset (quota exhausted), the backoff lasts at least until
# then, so the poller never spends the next cycles on requests that are certain to fail.
_BACKOFF_BASE_SECONDS = 60
_BACKOFF_MAX_SECONDS = 1800

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def format_relative(dt: datetime | None, *, now: datetime | None = None) -> str:
    """Humanize a timestamp as the prototype's ``synced 2m ago`` strings."""
    if dt is None:
        return "never"
    now = now or datetime.now(UTC)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    delta = now - dt
    secs = int(delta.total_seconds())
    if secs < 0:
        # dt is in the future. Sub-minute is benign clock skew (a just-written timestamp can
        # read a few ms ahead of `now`); anything larger is anomalous, so surface it honestly
        # rather than masking a clock/data problem as a fresh "just now" (Constitution VIII).
        return "just now" if secs > -60 else "in the future"
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    if secs < 172800:
        return "yesterday"
    return f"{secs // 86400}d ago"


# Single-sourced in services.freshness; re-exported here for existing importers.
is_stale = _freshness_is_stale


class SyncService:
    """Owns the scheduler, per-connection backoff and per-connection sync locks."""

    def __init__(self, sessionmaker: async_sessionmaker | None = None) -> None:
        self._sessionmaker = sessionmaker or get_sessionmaker()
        self._scheduler: AsyncIOScheduler | None = None
        # Per-connection failure backoff state (consulted only by the scheduled sync_all).
        self._fail_streak: dict[str, int] = {}
        self._backoff_until: dict[str, datetime] = {}
        # One sync per connection at a time (spec 006 FR-017): a trigger that arrives while
        # that connection is syncing is coalesced instead of starting a second provider pass.
        self._locks: dict[str, asyncio.Lock] = {}

    def _record_failure(
        self, connection_id: str, *, retry_after_seconds: float | None = None
    ) -> datetime:
        """Grow the connection's backoff window exponentially; return when it next polls.

        A provider reset hint later than the exponential window wins (quota exhaustion).
        """
        streak = self._fail_streak.get(connection_id, 0) + 1
        self._fail_streak[connection_id] = streak
        delay = float(min(_BACKOFF_BASE_SECONDS * (2 ** (streak - 1)), _BACKOFF_MAX_SECONDS))
        if retry_after_seconds is not None:
            delay = max(delay, retry_after_seconds)
        until = datetime.now(UTC) + timedelta(seconds=delay)
        self._backoff_until[connection_id] = until
        return until

    def _record_success(self, connection_id: str) -> None:
        """Clear any backoff once a connection's discovery succeeds again."""
        self._fail_streak.pop(connection_id, None)
        self._backoff_until.pop(connection_id, None)

    def is_syncing(self, connection_id: str) -> bool:
        lock = self._locks.get(connection_id)
        return lock is not None and lock.locked()

    async def ensure_seed(self) -> None:
        async with self._sessionmaker() as session:
            if get_settings().seed_demo_data and await seed_if_empty(session):
                log.info("sync.seeded", source="prototype-fixtures")
            # Demo fixtures are never synced, so facts they were stored without (an upgrade
            # past spec 018) come from the fixture itself; no-op without demo connections.
            filled = await backfill_demo_facts(session)
            if filled:
                log.info("sync.demo_facts_backfilled", repos=filled)

    async def sync_connection(self, connection_id: str, *, trigger: str = "manual") -> int:
        """Run one sync attempt for a connection; returns the number of repos observed.

        ``trigger`` is ``scheduled`` | ``manual`` | ``allowlist`` (recorded on the attempt).
        Never raises for provider trouble: every outcome is recorded on the connection and
        the last good snapshots are served meanwhile (SC-009).
        """
        lock = self._locks.setdefault(connection_id, asyncio.Lock())
        if lock.locked():
            # Checked and acquired with no await in between, so this is race-free on the loop.
            log.info(
                "sync.coalesced",
                connection=connection_id,
                trigger=trigger,
                note="a sync of this connection is already running",
            )
            return 0
        async with lock:
            with metered() as meter:
                return await self._sync_locked(connection_id, trigger, meter)

    async def _sync_locked(self, connection_id: str, trigger: str, meter: RequestMeter) -> int:
        attempt: dict = {
            "trigger": trigger,
            "outcome": SyncOutcome.failed.value,
            "reason": None,
            "listing_complete": False,
            "listed": 0,
            "attempted": 0,
            "observed": 0,
            "failed": 0,
            "deferred": 0,
            "pruned": 0,
            "renamed": 0,
            "requests": 0,
            "retry_after_seconds": None,
            "revalidated": 0,
            "quota_remaining": None,
            "budget_stop": None,
        }
        async with self._sessionmaker() as session:
            row = await session.get(ConnectionRow, connection_id)
            if row is None:
                return 0
            connection = row.to_domain()
            if connection.is_demo:
                # A demo fixture has no provider to observe: nothing is attempted, and nothing
                # is recorded that would pass a fixture off as a fresh observation.
                log.info("sync.demo_skipped", connection=connection_id)
                return 0
            from hangar.services.connections import attach_credential

            # The ciphertext this attempt decrypts: what the provider says about the credential
            # is recorded only while it is still the stored one (#210).
            credential_used = row.credential_ciphertext
            try:
                attach_credential(connection, row)
                provider = provider_for(connection)
            except (CredentialEncryptionError, CredentialMissingError) as exc:
                # Fail closed and say so without the secret: a live connection whose credential
                # is missing or unreadable is never simulated or called anonymously (spec 003).
                log.warning(
                    "sync.credential_unavailable",
                    connection=connection_id,
                    reason=type(exc).__name__,
                    note="serving last good snapshots; replace the credential or restore the key",
                )
                attempt["reason"] = SyncReason.credential_unavailable.value
                await self._record_attempt(connection_id, attempt, meter)
                return 0

            try:
                discovery = await _discover(provider, connection)
            except ProviderRateLimited as exc:
                until = self._record_failure(
                    connection_id, retry_after_seconds=exc.retry_after_seconds
                )
                attempt["reason"] = SyncReason.rate_limited.value
                attempt["retry_after_seconds"] = _secs(exc.retry_after_seconds)
                log.warning(
                    "sync.rate_limited",
                    connection=connection_id,
                    stage="discovery",
                    backoff_until=until.isoformat(),
                    note="serving last good snapshots; waiting for the quota reset",
                )
                await self._record_attempt(connection_id, attempt, meter)
                return 0
            except ProviderCredentialRejected as exc:
                # Expired, revoked or uninstalled (spec 013): name it so the operator can
                # reconnect, keep the last good snapshots, and never simulate data instead.
                until = self._record_failure(connection_id)
                attempt["reason"] = SyncReason.credential_rejected.value
                log.warning(
                    "sync.credential_rejected",
                    connection=connection_id,
                    error=str(exc),
                    backoff_until=until.isoformat(),
                    note="serving last good snapshots; reconnect or replace the credential",
                )
                await self._record_attempt(
                    connection_id,
                    attempt,
                    meter,
                    credential_rejected=True,
                    credential_used=credential_used,
                )
                return 0
            except Exception as exc:  # noqa: BLE001 - resilience boundary (whole connection)
                until = self._record_failure(connection_id)
                log.warning(
                    "sync.connection_failed",
                    connection=connection_id,
                    error=str(exc),
                    fail_streak=self._fail_streak[connection_id],
                    backoff_until=until.isoformat(),
                    note="serving last good snapshots; backing off",
                )
                attempt["reason"] = SyncReason.provider_error.value
                await self._record_attempt(connection_id, attempt, meter)
                return 0

            # Archived repos leave the active fleet (they cannot change); the operator's
            # allowlist then scopes what is watched (None = watch all).
            active = [r for r in discovery.repos if not r.archived]
            if connection.repo_allowlist is not None:
                allow = set(connection.repo_allowlist)
                active = [r for r in active if r.name in allow]
                await repo.prune_repos_outside_allowlist(
                    session, connection_id, connection.repo_allowlist
                )
            attempt["listing_complete"] = discovery.complete
            attempt["listed"] = len(active)
            listed_names = {r.name for r in active}
            pid_of = {r.name: r.provider_id for r in active}

            # Reconcile ONLY on an authoritative listing (FR-011/FR-012).
            cached = await repo.repo_sync_state(session, connection_id)
            if discovery.complete:
                # A rename is a cached repo whose provider id is now listed under another
                # name. All renames move together, so chains and swaps keep every snapshot.
                # A target already cached with the SAME provider id (the new name was observed
                # while an earlier, partial listing could not confirm the rename) is the
                # fresher snapshot: it is kept and the old row is simply pruned. If several
                # cached rows claim one provider id, only the most recently attempted moves.
                by_pid = {r.provider_id: r.name for r in active if r.provider_id}
                renames: dict[str, str] = {}
                claimed: set[str] = set()
                for name, (_at, pid) in sorted(
                    cached.items(), key=lambda kv: _order_at(kv[1][0]), reverse=True
                ):
                    target = by_pid.get(pid) if pid else None
                    if target is None or target == name or target in claimed:
                        continue
                    if cached.get(target, (None, None))[1] == pid:
                        continue
                    renames[name] = target
                    claimed.add(target)
                if renames:
                    await repo.rename_repos(session, connection_id, renames)
                    attempt["renamed"] = len(renames)
                    log.info("sync.repos_renamed", connection=connection_id, renames=renames)
                pruned = await repo.prune_repos_not_listed(session, connection_id, listed_names)
                attempt["pruned"] = len(pruned)
                if pruned:
                    log.info(
                        "sync.repos_pruned",
                        connection=connection_id,
                        repos=pruned,
                        note="no longer listed by an authoritative discovery",
                    )
                cached = await repo.repo_sync_state(session, connection_id)

            # Fair progress (FR-016): never-attempted first, then least recently attempted.
            def _order(name: str) -> tuple[bool, datetime, str]:
                at = cached.get(name, (None, None))[0]
                if at is not None and at.tzinfo is None:
                    at = at.replace(tzinfo=UTC)
                return (at is not None, at or _EPOCH, name)

            order = sorted(listed_names, key=_order)
            batch = order[: get_settings().sync_repos_per_cycle]
            rate_limited: ProviderRateLimited | None = None
            rejected: ProviderCredentialRejected | None = None
            observed = failed = 0
            budget_stop: str | None = None
            quota_reset: datetime | None = None

            # Per-repo isolation: a single repo's failure must not discard the snapshots
            # of repos already synced this cycle (SC-009). Each success is committed
            # immediately so a later failure can only roll back its own partial work.
            for ref in batch:
                # Request budget (#226): stop before a repo once this cycle has spent its share
                # of the provider's hourly quota, or the provider reports the reserve reached.
                # The repos left are deferred to a later cycle (fair order), never failed.
                quota = _quota_of(provider, connection)
                budget_stop = _budget_stop(meter, quota)
                if budget_stop is not None:
                    quota_reset = quota.reset_at if quota is not None else None
                    break
                started = datetime.now(UTC)
                try:
                    existing = await session.get(RepoRow, (ref, connection_id))
                    previous = existing.to_domain() if existing else None
                    snapshot = await provider.interrogate(connection, ref, previous=previous)
                    if snapshot is None:
                        # Listed, but its own resource is unreadable (404/403): keep the last
                        # good snapshot and say so; it is not pruned for this (FR-013).
                        failed += 1
                        await self._mark_repo(
                            session, connection_id, ref, SyncErrorCode.inaccessible, started
                        )
                        continue
                    if pid_of.get(ref):
                        snapshot.provider_repo_id = pid_of[ref]
                    await self._upsert_repo(session, snapshot, observed_from=started)
                    await session.commit()
                    observed += 1
                except ProviderRateLimited as exc:
                    # Quota exhausted: stop this connection's cycle at once — every further
                    # request would fail and burn the reset window (FR-009).
                    await session.rollback()
                    failed += 1
                    await self._mark_repo(
                        session, connection_id, ref, SyncErrorCode.rate_limited, started
                    )
                    rate_limited = exc
                    break
                except ProviderCredentialRejected as exc:
                    # The credential was refused mid-cycle (revoked or uninstalled since the
                    # listing): every further request would be refused too, so stop here and
                    # name it rather than failing each remaining repo as a generic error.
                    await session.rollback()
                    failed += 1
                    await self._mark_repo(session, connection_id, ref, SyncErrorCode.error, started)
                    rejected = exc
                    break
                except Exception as exc:  # noqa: BLE001 - resilience boundary (one repo)
                    log.warning(
                        "sync.repo_failed",
                        connection=connection_id,
                        repo=ref,
                        error=str(exc),
                        note="keeping last good snapshot for this repo",
                    )
                    await session.rollback()
                    failed += 1
                    await self._mark_repo(session, connection_id, ref, SyncErrorCode.error, started)

            final_quota = _quota_of(provider, connection)
            attempt["quota_remaining"] = final_quota.remaining if final_quota else None

        attempted = observed + failed
        attempt.update(
            attempted=attempted,
            observed=observed,
            failed=failed,
            deferred=len(order) - attempted,
            budget_stop=budget_stop,
        )
        if rate_limited is not None:
            until = self._record_failure(
                connection_id, retry_after_seconds=rate_limited.retry_after_seconds
            )
            attempt["reason"] = SyncReason.rate_limited.value
            attempt["retry_after_seconds"] = _secs(rate_limited.retry_after_seconds)
            log.warning(
                "sync.rate_limited",
                connection=connection_id,
                stage="repos",
                backoff_until=until.isoformat(),
                deferred=attempt["deferred"],
            )
        elif rejected is not None:
            until = self._record_failure(connection_id)
            attempt["reason"] = SyncReason.credential_rejected.value
            log.warning(
                "sync.credential_rejected",
                connection=connection_id,
                stage="repos",
                error=str(rejected),
                backoff_until=until.isoformat(),
                deferred=attempt["deferred"],
                note="serving last good snapshots; reconnect or replace the credential",
            )
        else:
            # Discovery succeeded (repos were listable) — clear any prior backoff.
            self._record_success(connection_id)
            if budget_stop == _QUOTA_RESERVE and quota_reset is not None:
                # Nothing to gain polling before the window resets: scheduled cycles skip
                # this connection until then (a manual refresh still runs). Not a failure.
                if quota_reset > datetime.now(UTC):
                    self._backoff_until[connection_id] = quota_reset
            if budget_stop is not None:
                log.info(
                    "sync.budget_reached",
                    connection=connection_id,
                    stop=budget_stop,
                    deferred=attempt["deferred"],
                    quota_cost=meter.quota_cost,
                    note="remaining repos are deferred to a later cycle",
                )
            if not discovery.complete:
                attempt["reason"] = SyncReason.listing_incomplete.value
            elif failed:
                attempt["reason"] = SyncReason.repo_errors.value
        if attempt["reason"] is None:
            attempt["outcome"] = SyncOutcome.ok.value
        elif attempted and observed == 0:
            attempt["outcome"] = SyncOutcome.failed.value
        else:
            attempt["outcome"] = SyncOutcome.partial.value
        # The provider listed repos with this credential, so it accepted it — unless it refused
        # it later in the cycle (#210).
        await self._record_attempt(
            connection_id,
            attempt,
            meter,
            credential_rejected=rejected is not None,
            credential_used=credential_used,
        )
        return observed

    async def _record_attempt(
        self,
        connection_id: str,
        attempt: dict,
        meter: RequestMeter,
        *,
        credential_rejected: bool | None = None,
        credential_used: bytes | None = None,
    ) -> None:
        """Persist the attempt summary; advance ``last_sync_at`` only on ``ok`` (FR-002).

        ``credential_rejected`` is the provider's verdict on the credential this attempt used
        (``None`` = the attempt learned nothing about it, e.g. a rate limit or an outage),
        recorded on the connection in the same commit (#210)."""
        attempt["requests"] = meter.count
        attempt["revalidated"] = meter.not_modified
        now = datetime.now(UTC)
        try:
            async with self._sessionmaker() as session:
                row = await session.get(ConnectionRow, connection_id)
                if row is None:
                    return
                row.last_attempt_at = now
                row.last_attempt = dict(attempt)
                if attempt["outcome"] == SyncOutcome.ok.value:
                    row.last_sync_at = now
                if credential_rejected is not None:
                    from hangar.services.connections import record_credential_verdict

                    await record_credential_verdict(
                        session,
                        connection_id,
                        rejected=credential_rejected,
                        credential_used=credential_used,
                        detected_by="sync",
                    )
                await session.commit()
        except Exception as exc:  # noqa: BLE001
            log.warning("sync.record_attempt_failed", connection=connection_id, error=str(exc))
        log.info("sync.attempt", connection=connection_id, **attempt)

    async def _mark_repo(
        self,
        session: AsyncSession,
        connection_id: str,
        ref: str,
        code: SyncErrorCode,
        attempted_at: datetime,
    ) -> None:
        """Record a failed attempt on a cached repo, leaving its snapshot untouched."""
        try:
            row = await session.get(RepoRow, (ref, connection_id))
            if row is not None:
                row.last_attempt_at = attempted_at
                row.sync_error = code.value
                await session.commit()
        except Exception as exc:  # noqa: BLE001
            await session.rollback()
            log.warning("sync.mark_repo_failed", connection=connection_id, repo=ref, error=str(exc))

    async def _upsert_repo(
        self, session: AsyncSession, snapshot: Repo, *, observed_from: datetime | None = None
    ) -> None:
        # Key on (id, connection_id) so a repo of the same name under another connection
        # is never overwritten (composite PK).
        row = await session.get(RepoRow, (snapshot.id, snapshot.connection_id))
        if row is None:
            row = RepoRow(id=snapshot.id, connection_id=snapshot.connection_id)
            session.add(row)
        now = datetime.now(UTC)
        row.description = snapshot.description
        row.default_branch = snapshot.default_branch
        row.open_prs = snapshot.open_prs
        row.bot_prs = snapshot.bot_prs
        row.ci_status = snapshot.ci_status.value
        row.alerts = {
            "critical": snapshot.alerts.critical,
            "high": snapshot.alerts.high,
            "moderate": snapshot.alerts.moderate,
            "low": snapshot.alerts.low,
        }
        row.release_pending_days = snapshot.release_pending_days
        row.fails = snapshot.fails
        row.unknowns = snapshot.unknowns
        row.evaluated = list(snapshot.evaluated) if snapshot.evaluated is not None else None
        row.unknown_reasons = {k: v.value for k, v in snapshot.unknown_reasons.items()} or None
        row.suppressions = snapshot.suppressions or None
        # Detector evidence is replaced on every observation. ``accepted_checks`` is NOT
        # written here: only an operator's acceptance changes it (issue #263).
        row.check_details = snapshot.check_details or None
        # Repository facts (spec 018) are replaced on every observation, like the detector's
        # evidence. ``applicability_overrides`` is NOT written here: only an operator changes it.
        row.traits = traits_to_json(snapshot.traits)
        row.license_spdx = snapshot.license_spdx
        row.pull_requests = [p.model_dump() for p in snapshot.pull_requests]
        # A successful observation (fresh or revalidated): fresh, error cleared (FR-006).
        row.last_evaluated_at = now
        row.last_attempt_at = observed_from or now
        row.sync_error = None
        if snapshot.provider_repo_id is not None:
            row.provider_repo_id = snapshot.provider_repo_id
        # The commit this read evaluated (#222) — replaced on every observation, so a read that
        # could not determine it clears an older revision rather than claiming it still holds.
        row.observed_revision = snapshot.observed_revision
        # Webhook ordering baseline (R7): the poll replaces all webhook-derived state. The
        # watermark is when this repo's read STARTED, so a delivery for a change after it is
        # still applied. Only an adapter that reported every open PR yields a usable baseline.
        watermark = (observed_from or now).isoformat()
        if len(snapshot.pr_marks) == snapshot.open_prs:
            row.event_state = {
                "watermark": watermark,
                "ci_at": watermark,
                "prs": {
                    n: {
                        "open": m.open,
                        "bot": m.bot,
                        "at": m.at.isoformat() if m.at is not None else None,
                    }
                    for n, m in snapshot.pr_marks.items()
                },
            }
        else:
            row.event_state = {"watermark": watermark, "ci_at": watermark, "prs": None}

    async def sync_all(self, *, trigger: str = "scheduled") -> None:
        """Sync every connection in turn. Connections still in failure backoff are skipped,
        for scheduled and fleet-wide manual refreshes alike (a single-connection manual
        refresh calls :meth:`sync_connection` directly and bypasses it)."""
        async with self._sessionmaker() as session:
            connections = await repo.list_connections(session)
        now = datetime.now(UTC)
        for connection in connections:
            until = self._backoff_until.get(connection.id)
            if until is not None and until > now:
                log.info(
                    "sync.skip_backoff",
                    connection=connection.id,
                    backoff_until=until.isoformat(),
                    fail_streak=self._fail_streak.get(connection.id, 0),
                )
                continue
            await self.sync_connection(connection.id, trigger=trigger)

    def start(self) -> None:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler

        scheduler = AsyncIOScheduler()
        self._scheduler = scheduler
        interval = get_settings().poll_interval_seconds
        # Guard against the cycle overlapping itself: if one run outlasts the interval,
        # coalesce the queued runs into one and never let two fire concurrently (which would
        # double the provider load and race on snapshot writes). A late run within one
        # interval still fires; older misfires are dropped.
        scheduler.add_job(
            self.sync_all,
            "interval",
            seconds=interval,
            id="poll-all",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=interval,
        )
        scheduler.start()
        log.info("sync.scheduler_started", interval_seconds=interval)

    def shutdown(self) -> None:
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=False)
            self._scheduler = None


def _order_at(at: datetime | None) -> datetime:
    """A comparable, timezone-aware attempt time (SQLite returns naive UTC)."""
    if at is None:
        return _EPOCH
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


def _quota_of(provider: RepoProvider, connection: ProviderConnection) -> QuotaState | None:
    """The quota the provider last reported for the connection; None when it reports none
    (an adapter without a ``quota`` method, or one that has not seen a reply yet)."""
    quota_of = getattr(provider, "quota", None)
    if quota_of is None:
        return None
    quota = quota_of(connection)
    return quota if isinstance(quota, QuotaState) else None


_QUOTA_RESERVE = "quota_reserve"
_REQUEST_BUDGET = "request_budget"


def _budget_stop(meter: RequestMeter, quota: QuotaState | None) -> str | None:
    """Why this cycle must not interrogate another repo, or None (issue #226).

    Only a provider-reported quota bounds a cycle. With ``share`` = ``sync_quota_share``:
    the provider's ``remaining`` at or below ``limit x (1 - share)`` is the reserve left for
    everything but the poller; and a cycle's own spend (requests answered 304 excluded — GitHub
    does not charge them) is capped at ``limit x share x poll_interval / 3600``, so the
    poller's spend per hour stays within ``limit x share`` plus one repo per cycle.
    """
    if quota is None:
        return None
    settings = get_settings()
    share = settings.sync_quota_share
    # Whole requests: limit x (1 - share) in floating point can land a hair under the
    # integer it means (5000 x 0.2 = 999.99…), which would let the poller take the reserve.
    reserve = quota.limit - round(quota.limit * share)
    # A report from a window that has since reset says nothing about what is left now; the
    # next response reports the new window. Only the per-cycle allowance applies until then.
    window_open = quota.reset_at is None or quota.reset_at > datetime.now(UTC)
    if window_open and quota.remaining <= reserve:
        return _QUOTA_RESERVE
    allowance = quota.limit * share * settings.poll_interval_seconds / 3600
    if meter.quota_cost >= allowance:
        return _REQUEST_BUDGET
    return None


def _secs(value: float | None) -> int | None:
    return None if value is None else max(0, round(value))


async def _discover(provider: RepoProvider, connection: ProviderConnection) -> Discovery:
    """The provider's discovery. An adapter (or test double) that only offers ``list_repos``
    cannot say whether its listing is complete, so its listing is never authoritative."""
    discover = getattr(provider, "discover_repos", None)
    if discover is not None:
        result: Discovery = await discover(connection)
        return result
    names = await provider.list_repos(connection)
    return Discovery([DiscoveredRepo(name=n) for n in names], complete=False)
