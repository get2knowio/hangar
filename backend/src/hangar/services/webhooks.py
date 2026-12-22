"""Webhook reconciliation (FR-033, Constitution VI; spec 006 FR-019–FR-023).

Provider-specific verification + parsing live behind the RepoProvider seam
(``verify_webhook`` / ``parse_webhook``); this service only applies the normalized
:class:`~hangar.providers.base.WebhookEvent` to the cached snapshot.

Deliveries are at-least-once and unordered, so every application is idempotent and
order-safe (research.md R7). Each repo keeps an ``event_state`` written by its last poll:

* ``watermark`` — when that poll started reading the repo. Anything older is already
  reflected in the snapshot, so an older delivery changes nothing.
* ``ci_at`` — the time of the latest CI observation (poll or delivery). A CI delivery applies
  only when newer, and updates the ``ci_workflow_green`` determination with the status.
* ``prs`` — every PR the cache knows, by number, with open/bot and the provider's time of its
  latest known change. A delivery no newer than that is a duplicate or stale and is ignored;
  ``open_prs`` / ``bot_prs`` are recounted from the set, so they cannot go negative and bot
  never exceeds open.

A delivery with no orderable timestamp, or for a repo without a poll baseline, is not
applied. The next poll replaces all of this with the provider's answer (eventual agreement),
and a missed delivery is simply picked up then.
"""

from __future__ import annotations

from datetime import UTC, datetime

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.domain.models import CIStatus
from hangar.persistence.models import RepoRow
from hangar.providers.base import WebhookEvent

log = structlog.get_logger(__name__)

_CI_CHECK = "ci_workflow_green"
_PR_DETAIL_CAP = 20


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


async def apply_event(session: AsyncSession, event: WebhookEvent, connection_id: str) -> bool:
    """Apply a verified, normalized event to the snapshot. Returns True if the repo changed.

    The repo is resolved by ``(name, connection_id)`` — the connection comes from the
    webhook URL — so a same-named repo on another connection is never touched.
    """
    row = await session.get(RepoRow, (event.repo_name, connection_id))
    if row is None:
        return False  # not a repo this connection holds; discovery will pick it up if real
    at = event.event_at
    state = dict(row.event_state or {})
    watermark = _parse(state.get("watermark"))
    if at is None or watermark is None:
        log.info(
            "webhook.not_orderable",
            repo=event.repo_name,
            connection=connection_id,
            has_event_time=at is not None,
            has_baseline=watermark is not None,
            note="left for the next poll to reconcile",
        )
        return False

    changed = False
    if event.ci_status in (CIStatus.passing.value, CIStatus.fail.value):
        ci_at = _parse(state.get("ci_at")) or watermark
        if at > ci_at:
            _apply_ci(row, event.ci_status, state)
            state["ci_at"] = at.isoformat()
            changed = True

    if event.pr_number is not None and event.pr_open is not None:
        prs = state.get("prs")
        if isinstance(prs, dict) and at > watermark:
            key = str(event.pr_number)
            known = prs.get(key) or {}
            known_at = _parse(known.get("at"))
            if known_at is None or at > known_at:
                prs = {
                    **prs,
                    key: {"open": event.pr_open, "bot": event.pr_is_bot, "at": at.isoformat()},
                }
                state["prs"] = prs
                row.open_prs = sum(1 for m in prs.values() if m.get("open"))
                row.bot_prs = sum(1 for m in prs.values() if m.get("open") and m.get("bot"))
                _apply_pr_detail(row, event)
                changed = True

    if changed:
        row.event_state = state  # a new dict, so the JSON column is flagged dirty
        await session.commit()
        log.info("webhook.applied", repo=event.repo_name, connection=connection_id)
    else:
        log.info(
            "webhook.ignored",
            repo=event.repo_name,
            connection=connection_id,
            note="duplicate, stale or not applicable",
        )
    return changed


def _apply_ci(row: RepoRow, status: str, state: dict) -> None:
    """Set the CI status and keep the ``ci_workflow_green`` determination in step with it,
    exactly as the detector would decide it from the same run (pass ⇒ not failing)."""
    row.ci_status = status
    if row.evaluated is None or _CI_CHECK not in row.evaluated:
        return  # the detector never evaluated it on this repo; do not invent a determination
    # A delivery changes a determination the poll did not read at ``observed_revision`` (the
    # run may be for a newer commit), so the snapshot no longer reflects one evaluated
    # revision: stop claiming it until the next full read records one again (#222).
    # ``state`` is the caller's copy of ``event_state``, written back once it is done.
    if row.observed_revision is not None:
        row.observed_revision = None
        state["revision_superseded"] = True
    fails = [f for f in (row.fails or []) if f != _CI_CHECK]
    if status == CIStatus.fail.value:
        fails.append(_CI_CHECK)
    row.fails = sorted(set(fails))
    row.unknowns = [u for u in (row.unknowns or []) if u != _CI_CHECK]
    if row.unknown_reasons:
        row.unknown_reasons = {k: v for k, v in row.unknown_reasons.items() if k != _CI_CHECK}
    # A run's status replaces whatever the poll recorded about it — including "no CI is
    # configured" (#275), which a delivered run disproves.
    if row.check_details and _CI_CHECK in row.check_details:
        row.check_details = {k: v for k, v in row.check_details.items() if k != _CI_CHECK} or None


def _apply_pr_detail(row: RepoRow, event: WebhookEvent) -> None:
    """Keep the activity strip (most recent open PRs) in step with the counts."""
    details = [p for p in (row.pull_requests or []) if p.get("number") != event.pr_number]
    if event.pr_open and event.pr is not None:
        details.append(
            {
                "title": event.pr.title,
                "number": event.pr.number,
                "url": event.pr.url,
                "kind": event.pr.kind,
                "created_at": event.pr.created_at,
                "draft": event.pr.draft,
            }
        )
        details.sort(key=lambda p: p.get("created_at") or "", reverse=True)
    row.pull_requests = details[:_PR_DETAIL_CAP]
