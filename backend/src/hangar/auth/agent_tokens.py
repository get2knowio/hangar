"""Agent tokens — the credential of the opt-in MCP agent channel (spec 008).

Threat model in one paragraph: an agent token lets a coding agent *read* Hangar's assessment
of a few named repos and ask for a bounded re-read of one repo. It must never be a second,
weaker door into Hangar. So a token is:

- **issued** only by an operator who already passed the spec-003 boundary;
- **opaque and high-entropy** (``hgr_<id>_<secret>``, 256-bit secret), shown once, stored only
  as a SHA-256 digest and compared in constant time;
- **scoped** to an explicit connection list (optionally named repos) and to read scopes;
- **short-lived** (mandatory expiry, at most 90 days) and **revocable** with effect on the
  next request (nothing caches a decision);
- **bound to the access posture it was issued under**: honoured only in the same access mode,
  and only while its issuer still passes the CURRENT allowlist — so enabling protection,
  switching modes or removing the operator kills every token they issued;
- accepted **only** on the exact prefix ``/api/v1/agent/`` and the exact MCP endpoint ``/mcp``
  (spec 016), and only after the same middleware applies forward-auth's trusted-peer check (see
  ``auth/forward_auth.py``).

One more credential is accepted on the same paths, through the same :func:`authenticate`: the
**service token** (``HANGAR_AGENT_SERVICE_TOKEN``), a single long-lived secret the host operator
sets for an MCP front end or other trusted service. It is compared in constant time, holds
exactly :data:`SERVICE_TOKEN_SCOPES` (the read scopes, never ``fix:pr``) across every connection,
and is governed by the same channel switch and forward-auth proxy checks as an agent token. It is
not issued, listed or revoked in Hangar: rotating it means changing the variable and restarting.

This module holds no FastAPI routes; the middleware calls :func:`authenticate`.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import JSONResponse

from hangar.agent_contract import (
    AgentError,
    AgentErrorCode,
    AgentScope,
    AgentTokenInfo,
    RepoRef,
)
from hangar.config import AccessMode, Settings

AGENT_PREFIX = "/api/v1/agent/"
# The in-app MCP endpoint (spec 016). An exact path, never a prefix: ``/mcp/`` and ``/mcp/x`` are
# ordinary operator routes and get the ordinary boundary.
MCP_PATH = "/mcp"
TOKEN_PREFIX = "hgr_"
# hgr_<at_ + 12 hex>_<43 url-safe base64 chars> — parsed strictly; anything else is invalid.
_TOKEN_RE = re.compile(r"^hgr_(at_[0-9a-f]{12})_([A-Za-z0-9_-]{43})$")
# Per-token request budget (a stuck agent loop must not hammer Hangar).
RATE_LIMIT_REQUESTS = 120
RATE_LIMIT_WINDOW_SECONDS = 60
_LAST_USED_GRANULARITY = timedelta(seconds=60)

# The service token's principal (``HANGAR_AGENT_SERVICE_TOKEN``). Its id never collides with an
# issued token's (``at_`` + 12 hex), so verifications, rate budgets and audit actors
# (``agent:service-token``) stay its own.
SERVICE_TOKEN_ID = "service-token"
SERVICE_TOKEN_NAME = "Service token (HANGAR_AGENT_SERVICE_TOKEN)"
SERVICE_TOKEN_ISSUER = "host operator (HANGAR_AGENT_SERVICE_TOKEN)"
# Exactly the read scopes an issued token can hold. Never ``fix:pr``, whatever
# HANGAR_AGENT_FIX_PR says: the service token cannot open a pull request.
SERVICE_TOKEN_SCOPES: frozenset[AgentScope] = frozenset(
    {AgentScope.findings_read, AgentScope.verify}
)


def is_agent_path(path: str) -> bool:
    """Whether ``path`` belongs to the agent channel, where a token is required and accepted."""
    return path == MCP_PATH or path.startswith(AGENT_PREFIX)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> tuple[str, str, str]:
    """Return ``(token_id, plaintext, digest)`` for a fresh token."""
    token_id = "at_" + secrets.token_hex(6)
    secret = secrets.token_urlsafe(32)  # 32 bytes → 43 chars, 256 bits of entropy
    plaintext = f"{TOKEN_PREFIX}{token_id}_{secret}"
    return token_id, plaintext, _digest(plaintext)


@dataclass(slots=True)
class AgentPrincipal:
    """The authenticated agent on ``request.state.agent`` for one request."""

    token_id: str
    token_name: str
    scopes: frozenset[AgentScope]
    connection_ids: tuple[str, ...]
    repos: frozenset[tuple[str, str]] | None
    # ``None`` only for the service token, which has no expiry (it ends when the host operator
    # changes or unsets HANGAR_AGENT_SERVICE_TOKEN and restarts).
    expires_at: datetime | None
    issued_by: str

    def has(self, scope: AgentScope) -> bool:
        return scope in self.scopes

    def allows_connection(self, connection_id: str) -> bool:
        return connection_id in self.connection_ids

    def allows_repo(self, connection_id: str, repo_id: str) -> bool:
        if not self.allows_connection(connection_id):
            return False
        return self.repos is None or (connection_id, repo_id) in self.repos


# ------------------------------------------------------------------- error helpers
def agent_error(code: AgentErrorCode, message: str, action: str, **extra: Any) -> dict[str, Any]:
    return AgentError(code=code, message=message, action=action, **extra).model_dump(
        mode="json", exclude_none=True
    )


def agent_http_error(
    status: int, code: AgentErrorCode, message: str, action: str, **extra: Any
) -> HTTPException:
    headers = None
    retry = extra.get("retry_after_seconds")
    if retry is not None:
        headers = {"Retry-After": str(retry)}
    return HTTPException(
        status_code=status, detail=agent_error(code, message, action, **extra), headers=headers
    )


def agent_error_response(
    status: int, code: AgentErrorCode, message: str, action: str, **extra: Any
) -> JSONResponse:
    exc = agent_http_error(status, code, message, action, **extra)
    return JSONResponse({"detail": exc.detail}, status_code=status, headers=exc.headers)


INVALID_TOKEN_ACTION = (
    "Ask the operator for a current agent token (Providers → Agent access) and update the "
    "MCP client configuration. Tokens expire, can be revoked, and stop working when Hangar's "
    "access mode or operator allowlist changes."
)


# ------------------------------------------------------------------- rate limiting
@dataclass(slots=True)
class _Window:
    hits: deque[float] = field(default_factory=deque)


class RateLimiter:
    """Sliding-window request budget per token id (process-local)."""

    def __init__(
        self, limit: int = RATE_LIMIT_REQUESTS, window: float = RATE_LIMIT_WINDOW_SECONDS
    ) -> None:
        self.limit = limit
        self.window = window
        self._windows: dict[str, _Window] = {}

    def check(self, key: str, now: float | None = None) -> int | None:
        """Record one hit; return seconds to wait when over budget, else None."""
        now = time.monotonic() if now is None else now
        w = self._windows.setdefault(key, _Window())
        while w.hits and now - w.hits[0] >= self.window:
            w.hits.popleft()
        if len(w.hits) >= self.limit:
            return max(1, int(self.window - (now - w.hits[0])) + 1)
        w.hits.append(now)
        return None

    def reset(self) -> None:
        self._windows.clear()


limiter = RateLimiter()


# ------------------------------------------------------------------- authentication
def issuer_still_admitted(row: Any, settings: Settings) -> bool:
    """Whether the token's issuer passes the CURRENT allowlist of the current mode."""
    mode = settings.access_mode
    if mode is AccessMode.disabled:
        return True
    if mode is AccessMode.forward_auth:
        return row.issued_by.strip() in settings.forward_auth_allowed_users_list
    if mode is AccessMode.oidc:
        from hangar.auth.oidc import session_admitted

        return session_admitted(
            {
                "actor": row.issued_by,
                "sub": row.issuer_sub or "",
                "groups": list(row.issuer_groups or []),
            },
            settings,
        )
    return False


def bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


async def authenticate(
    session: AsyncSession, token: str | None, settings: Settings, now: datetime | None = None
) -> tuple[AgentPrincipal | None, str]:
    """Resolve a presented token to a principal, or ``(None, reason)``.

    The reason is for the server log only; the client always gets one generic 401 so the
    response is not an oracle for which check failed.

    The configured service token is tried first, in constant time; anything else goes through
    the issued-token checks below, so a bearer that matches neither is refused exactly as before.
    """
    from hangar.persistence.models import AgentTokenRow

    if not token:
        return None, "missing"
    if is_service_token(token, settings):
        return await _service_principal(session), "ok"
    m = _TOKEN_RE.match(token)
    if m is None:
        return None, "malformed"
    row = await session.get(AgentTokenRow, m.group(1))
    if row is None:
        return None, "unknown"
    if not hmac.compare_digest(row.token_hash, _digest(token)):
        return None, "wrong_secret"
    now = now or datetime.now(UTC)
    if row.revoked_at is not None:
        return None, "revoked"
    if _aware(row.expires_at) <= now:
        return None, "expired"
    mode = settings.access_mode
    if mode is None or row.issued_access_mode != mode.value:
        return None, "access_mode_changed"
    if not issuer_still_admitted(row, settings):
        return None, "issuer_not_admitted"
    if row.last_used_at is None or now - _aware(row.last_used_at) >= _LAST_USED_GRANULARITY:
        row.last_used_at = now
        await session.commit()
    repos = (
        frozenset((r["connection_id"], r["repo_id"]) for r in row.repos)
        if row.repos is not None
        else None
    )
    return (
        AgentPrincipal(
            token_id=row.id,
            token_name=row.name,
            scopes=frozenset(AgentScope(s) for s in row.scopes if s in _SCOPE_VALUES),
            connection_ids=tuple(row.connection_ids),
            repos=repos,
            expires_at=_aware(row.expires_at),
            issued_by=row.issued_by,
        ),
        "ok",
    )


_SCOPE_VALUES = frozenset(s.value for s in AgentScope)


def is_service_token(token: str, settings: Settings) -> bool:
    """Whether ``token`` is the configured service token (constant-time; False when unset)."""
    configured = settings.agent_service_token
    if not configured:
        return False
    # Bytes, not str: compare_digest refuses non-ASCII str, and a presented header may hold any.
    return hmac.compare_digest(token.encode(), configured.encode())


async def _service_principal(session: AsyncSession) -> AgentPrincipal:
    """The service token's principal: read scopes over every connection that exists NOW.

    The connection list is read on every request, so a connection added or removed in Hangar is
    in or out of the service token's view on the next call; repositories are not narrowed.
    """
    from sqlalchemy import select

    from hangar.persistence.models import ConnectionRow

    ids = (await session.execute(select(ConnectionRow.id).order_by(ConnectionRow.id))).scalars()
    return AgentPrincipal(
        token_id=SERVICE_TOKEN_ID,
        token_name=SERVICE_TOKEN_NAME,
        scopes=SERVICE_TOKEN_SCOPES,
        connection_ids=tuple(ids),
        repos=None,
        expires_at=None,
        issued_by=SERVICE_TOKEN_ISSUER,
    )


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def token_info(
    row: Any, settings: Settings, now: datetime | None = None, *, channel_open: bool
) -> AgentTokenInfo:
    """The operator's view of a token. ``active`` is true only when the token would be
    honoured right now: the agent channel is on, and the token is not revoked, not expired,
    issued under the current access mode and its issuer is still admitted. ``suspended`` marks
    a token that would be honoured but for the channel being off (``channel_open`` false)."""
    now = now or datetime.now(UTC)
    mode = settings.access_mode
    usable = (
        row.revoked_at is None
        and _aware(row.expires_at) > now
        and mode is not None
        and row.issued_access_mode == mode.value
        and issuer_still_admitted(row, settings)
    )
    return AgentTokenInfo(
        id=row.id,
        name=row.name,
        scopes=[AgentScope(s) for s in row.scopes if s in _SCOPE_VALUES],
        connection_ids=list(row.connection_ids),
        repos=[RepoRef(**r) for r in row.repos] if row.repos is not None else None,
        issued_by=row.issued_by,
        issued_access_mode=row.issued_access_mode,
        created_at=_aware(row.created_at),
        expires_at=_aware(row.expires_at),
        revoked_at=_aware(row.revoked_at) if row.revoked_at else None,
        last_used_at=_aware(row.last_used_at) if row.last_used_at else None,
        active=usable and channel_open,
        suspended=usable and not channel_open,
    )
