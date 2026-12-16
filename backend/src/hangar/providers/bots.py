"""Dependency-update bot recognition — provider-neutral, single-sourced (Constitution I).

Both adapters classify a pull request by its author login so the aggregate ``bot_prs``
count and per-PR ``kind`` are computed identically across platforms. Each PR keeps its
real source (``dependabot`` | ``renovate`` | ``human``) — never lumped under one bot's
name (honest-state, Constitution VIII). Renovate runs on GitHub *and* Gitea, so this
lives outside any one provider package.
"""

from __future__ import annotations

from datetime import UTC, datetime

from hangar.domain.models import PrMark

# Recognized dependency-update bots, by author login.
_DEPENDABOT_LOGINS = ("dependabot[bot]", "dependabot-preview[bot]")
_RENOVATE_LOGINS = ("renovate[bot]", "renovate-bot")


def pr_kind(login: str | None) -> str:
    """Classify a PR by its author login: ``dependabot`` | ``renovate`` | ``human``."""
    if login in _DEPENDABOT_LOGINS:
        return "dependabot"
    if login in _RENOVATE_LOGINS:
        return "renovate"
    return "human"


def is_bot_login(login: str | None) -> bool:
    """True when the login is a recognized dependency-update bot (Dependabot or Renovate)."""
    return pr_kind(login) != "human"


def parse_provider_time(value: object) -> datetime | None:
    """Parse a provider ISO-8601 timestamp (``...Z`` or with an offset) to an aware datetime.

    None when absent or unparseable — never a guessed time (an unorderable delivery is not
    applied, spec 006 FR-022).
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def pr_marks_from(pulls: list) -> dict[str, PrMark]:
    """One :class:`PrMark` per open PR read by the poll (GitHub and Gitea share the fields
    used: ``number``, ``user.login``, ``updated_at``)."""
    marks: dict[str, PrMark] = {}
    for pr in pulls:
        if not isinstance(pr, dict) or pr.get("number") is None:
            continue
        login = (pr.get("user") or {}).get("login")
        marks[str(pr["number"])] = PrMark(
            open=True, bot=is_bot_login(login), at=parse_provider_time(pr.get("updated_at"))
        )
    return marks
