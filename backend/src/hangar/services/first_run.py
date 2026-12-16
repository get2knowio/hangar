"""First-run guidance (spec 014, contracts/first-run-api.md).

Derives, from state Hangar already holds, where a new operator stands on the way from an empty
instance to a useful one: protected access → an encryption key → a (read-only) connection → a
first sync → a failing check and the safest next action for it. Nothing here is stored and
nothing calls a provider: the inputs are settings, connection rows (with their recorded sync
attempts) and the cached fleet snapshot the overview already reads (Constitution VI/VIII).

The safest next action is derived from the check's tier on the target's connection and is
never a write (Principle II): a deep link built by the provider adapter (Principle I), the fix
*preview* (which writes nothing until the operator confirms, spec 009), or the check's guidance.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

from hangar.config import AccessMode, Settings
from hangar.domain.models import (
    Check,
    Determination,
    Policy,
    ProviderConnection,
    RemediationTier,
    Repo,
    Severity,
    SyncOutcome,
)
from hangar.domain.policy import RemediationMap, determination, enabled_checks

StepState = Literal["done", "todo", "waiting", "attention"]
# The adapter's ``deep_link(connection, repo, check_id)`` — built by the provider, never here.
DeepLink = Callable[[ProviderConnection, Repo, str], str]
DeepLinkFor = Callable[[ProviderConnection], DeepLink | None]

GUIDE = "docs/quickstart.md"

# Most severe first; within a severity, catalog order decides (deterministic, FR clarification).
_SEVERITY_RANK = {Severity.high: 0, Severity.medium: 1, Severity.low: 2}

# What a recorded sync reason means to someone on their first run.
_REASON_TEXT = {
    "provider_error": "the provider refused or could not be reached",
    "rate_limited": "the provider rate-limited Hangar",
    "credential_unavailable": "the stored credential is missing or cannot be decrypted",
    "credential_rejected": "the provider rejected the stored credential (expired, revoked or "
    "uninstalled); replace it or reconnect on the Providers screen",
    "listing_incomplete": "the provider returned only part of the repository list",
    "repo_errors": "some repositories could not be read",
}


@dataclass(frozen=True)
class ConnectionFacts:
    """One connection as the guide needs it: the domain object and its credential state."""

    connection: ProviderConnection
    credential_status: str  # demo | ok | missing | unreadable | rejected


def _step(
    step_id: str, state: StepState, detail: str, action: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {"id": step_id, "state": state, "detail": detail, "action": action}


def _docs(anchor: str, label: str) -> dict[str, Any]:
    return {"kind": "docs", "label": label, "href": f"{GUIDE}#{anchor}", "connection_id": None}


def _repo_path(conn_id: str, repo_id: str, check_id: str) -> str:
    return f"/repos/{quote(conn_id, safe='')}/{quote(repo_id, safe='')}#check-{quote(check_id)}"


def _severity(policy: Policy, check_id: str) -> Severity:
    entry = policy.entry(check_id)
    return entry.severity if entry is not None else Severity.medium


# The review step's button names what it opens (docs/quickstart.md "Review a failing check").
_ACTION_LABEL = {
    "deep_link": "Open in the provider",
    "preview": "Review the fix",
    "guidance": "Read the guidance",
}


def _safest_action(
    check: Check, conn: ProviderConnection, repo: Repo, deep_link: DeepLink
) -> tuple[str, str]:
    """(action, href) for the least-privileged step the check's tier allows — never a write."""
    tier = check.tier_for(conn.granted_capabilities)
    if tier is RemediationTier.link:
        return "deep_link", deep_link(conn, repo, check.id)
    if tier in (RemediationTier.pr, RemediationTier.patch):
        # The preview reads the plan and writes nothing until the operator confirms.
        return "preview", _repo_path(conn.id, repo.id, check.id)
    return "guidance", f"/catalog#check-{quote(check.id)}"


def choose_target(
    repos: Iterable[Repo],
    connections: Mapping[str, ProviderConnection],
    policy: Policy,
    remediations: RemediationMap,
    eligible: set[str],
    deep_link_for: DeepLinkFor,
    *,
    simulated: bool,
) -> dict[str, Any] | None:
    """The most severe failing finding on an eligible connection, with its safest action.

    ``eligible`` is the set of connection ids that can be acted on. Keys are always the
    ``(connection, repo, check)`` triple, so same-named repos on two connections never merge.
    ``deep_link_for(conn)`` returns the adapter's ``deep_link`` callable, or None when the
    connection's provider cannot be reached from here (then the connection is skipped).
    """
    checks = enabled_checks(policy)
    best: tuple[Any, ...] | None = None
    for repo in repos:
        conn = connections.get(repo.connection_id)
        if conn is None or conn.id not in eligible:
            continue
        for order, check in enumerate(checks):
            det, _ = determination(repo, check.id, remediations)
            if det is not Determination.fail:
                continue
            key = (_SEVERITY_RANK[_severity(policy, check.id)], conn.label, conn.id, repo.id, order)
            if best is None or key < best[0]:
                best = (key, conn, repo, check)
    if best is None:
        return None
    _, conn, repo, check = best
    deep_link = deep_link_for(conn)
    if deep_link is None:  # callers pass only reachable connections; stay honest regardless
        return None
    action, href = _safest_action(check, conn, repo, deep_link)
    return {
        "connection_id": conn.id,
        "connection_label": conn.label,
        "repo_id": repo.id,
        "check_id": check.id,
        "check_label": check.label,
        "severity": _severity(policy, check.id).value,
        "action": action,
        "href": href,
        "simulated": simulated,
    }


def build_first_run(
    settings: Settings,
    can_store: bool,
    facts: list[ConnectionFacts],
    repos: list[Repo],
    policy: Policy,
    remediations: RemediationMap,
    deep_link_for: DeepLinkFor,
) -> dict[str, Any]:
    """The ``FirstRun`` document. Pure: every input is state Hangar already holds."""
    live = [f for f in facts if not f.connection.is_demo]
    demo = [f for f in facts if f.connection.is_demo]
    connections = {f.connection.id: f.connection for f in facts}

    steps: list[dict[str, Any]] = []

    # 1. protect access
    mode = settings.access_mode
    if mode is AccessMode.disabled or mode is None:
        steps.append(
            _step(
                "protect_access",
                "todo",
                "Access mode is 'disabled': there is no access control. Fine on 127.0.0.1 for a "
                "first look; choose forward-auth or oidc before anyone else can reach Hangar.",
                _docs("protect-access", "How to protect access"),
            )
        )
    else:
        steps.append(
            _step(
                "protect_access",
                "done",
                f"Access is protected ({mode.value}).",
            )
        )

    # 2. encryption key
    if can_store:
        steps.append(
            _step(
                "encryption_key",
                "done",
                "An encryption key is set; credentials can be stored.",
            )
        )
    else:
        steps.append(
            _step(
                "encryption_key",
                "todo",
                "HANGAR_SECRET_KEY is missing or unusable, so no provider credential can be stored.",
                _docs("encryption-key", "How to set the key"),
            )
        )

    # 3. connect (read-only recommended)
    if live:
        writable = [f.connection.label for f in live if f.connection.writes]
        detail = (
            f"{len(live)} live connection(s); all read-only."
            if not writable
            else f"{len(live)} live connection(s); writable: {', '.join(sorted(writable))}. "
            "Read-only is the recommended start."
        )
        steps.append(_step("connect", "done", detail))
    elif not can_store:
        steps.append(
            _step(
                "connect",
                "todo",
                "Set the encryption key first; then add a read-only connection scoped to the "
                "repositories you want to watch.",
                _docs("connect-read-only", "Why read-only first"),
            )
        )
    else:
        steps.append(
            _step(
                "connect",
                "todo",
                "Add a read-only connection scoped to the repositories you want to watch.",
                {
                    "kind": "route",
                    "label": "Add a connection",
                    "href": "/providers",
                    "connection_id": None,
                },
            )
        )

    # 4. first sync — from recorded attempts only
    synced = [f for f in live if f.connection.last_sync_at is not None]
    if not live:
        steps.append(_step("first_sync", "todo", "No live connection to sync yet."))
    elif synced:
        steps.append(
            _step(
                "first_sync",
                "done",
                f"{len(synced)} of {len(live)} live connection(s) synced successfully.",
            )
        )
    else:
        failed = sorted(
            (
                f
                for f in live
                if f.connection.last_attempt
                and f.connection.last_attempt.get("outcome") != SyncOutcome.ok.value
            ),
            key=lambda f: (f.connection.label, f.connection.id),
        )
        if failed:
            first = failed[0].connection
            reason = (first.last_attempt or {}).get("reason") or ""
            outcome = (first.last_attempt or {}).get("outcome") or "failed"
            why = _REASON_TEXT.get(reason, "see the Providers screen for details")
            steps.append(
                _step(
                    "first_sync",
                    "attention",
                    f"The first sync of {first.label} ended '{outcome}': {why}.",
                    {
                        "kind": "retry_sync",
                        "label": "Retry sync",
                        "href": None,
                        "connection_id": first.id,
                    },
                )
            )
        else:
            # No attempt has finished yet. Adding a connection does not sync it: the scheduled
            # poll does, or the operator starts it now.
            pending = min(live, key=lambda f: (f.connection.label, f.connection.id)).connection
            minutes = max(1, round(settings.poll_interval_seconds / 60))
            steps.append(
                _step(
                    "first_sync",
                    "waiting",
                    f"No sync of {pending.label} has finished yet. The scheduled poll runs it "
                    f"within {minutes} minute(s), or start it now; this page updates when it "
                    "lands.",
                    {
                        "kind": "retry_sync",
                        "label": "Sync now",
                        "href": None,
                        "connection_id": pending.id,
                    },
                )
            )

    # 5. review a failing check — live connections that can be acted on; else the demo
    simulated = not live and bool(demo)
    if simulated:
        eligible = {f.connection.id for f in demo}
    else:
        eligible = {f.connection.id for f in synced if f.credential_status == "ok"}
    # A connection whose adapter cannot be reached from here (provider isolation) offers no
    # action; it is left out rather than reported as "nothing failing".
    unreachable = {cid for cid in eligible if deep_link_for(connections[cid]) is None}
    eligible -= unreachable
    target = (
        choose_target(
            repos, connections, policy, remediations, eligible, deep_link_for, simulated=simulated
        )
        if eligible
        else None
    )
    if target is not None:
        verb = {
            "deep_link": "open it in the provider",
            "preview": "review the fix preview (nothing is written until you confirm)",
            "guidance": "read the check's guidance",
        }[target["action"]]
        prefix = "Demo: " if simulated else ""
        steps.append(
            _step(
                "review_finding",
                "done",
                f"{prefix}'{target['check_label']}' fails on {target['repo_id']} "
                f"({target['connection_label']}). Safest next action: {verb}.",
                {
                    "kind": "review",
                    "label": _ACTION_LABEL[target["action"]],
                    "href": target["href"],
                    "connection_id": target["connection_id"],
                },
            )
        )
    elif eligible:
        steps.append(
            _step(
                "review_finding",
                "done",
                "No failing checks on the synced connections.",
            )
        )
    elif synced and not simulated:
        # Synced, but no synced connection can be acted on from here: say why, never "clean".
        steps.append(
            _step(
                "review_finding",
                "todo",
                "The synced connections cannot be acted on from this instance (provider access "
                "is isolated or the credential is unavailable).",
            )
        )
    else:
        steps.append(
            _step(
                "review_finding",
                "todo",
                "A failing check and its safest next action appear here after the first sync.",
            )
        )

    return {
        "demo": {
            "fixture_connections": len(demo),
            "live_connections": len(live),
            "seeding_enabled": bool(settings.seed_demo_data),
            "mixed": bool(demo) and bool(live),
        },
        "steps": steps,
        "target": target,
        "complete": all(s["state"] == "done" for s in steps),
    }
