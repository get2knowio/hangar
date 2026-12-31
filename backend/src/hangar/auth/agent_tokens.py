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
exactly :data:`SERVICE_TOKEN_SCOPES` (``findings:read``; plus ``verify`` only with
``HANGAR_AGENT_SERVICE_TOKEN_VERIFY=true``; never ``fix:pr``) across every connection, and is
governed by the same channel switch and forward-auth proxy checks as an agent token. It is
not issued, listed or revoked in Hangar: rotating it means changing the variable and restarting.
An operator can narrow it on the Providers screen (``services/service_token_scope.py``): to a
chosen list of connections, and whether it may verify — read on every request and applied
through the principal's ``connection_ids``, the same path that scopes an issued token.

``HANGAR_AGENT_AUTH=platform`` hands agent identity and access to an authenticating platform in
front of Hangar: then the service token is the ONLY credential, and every other bearer — an
issued token included, valid or not — is refused before any lookup, with the same 401 as an
unknown token.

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
    AgentAuthMode,
    AgentError,
    AgentErrorCode,
    AgentScope,
    AgentTokenInfo,
    RepoRef,
    TokenSuspension,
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
# The service token reads findings and nothing else by default. ``verify`` (a fresh provider
# read of a repository, written as its stored evaluation) is added only with
# HANGAR_AGENT_SERVICE_TOKEN_VERIFY=true, because the service token reaches every connection.
# Never ``fix:pr``, whatever HANGAR_AGENT_FIX_PR says: it cannot open a pull request.
SERVICE_TOKEN_SCOPES: frozenset[AgentScope] = frozenset({AgentScope.findings_read})
SERVICE_TOKEN_VERIFY_SCOPES: frozenset[AgentScope] = SERVICE_TOKEN_SCOPES | {AgentScope.verify}

# Failed bearer authentication on the agent paths, per peer address (the address the request
# came from, as uvicorn reports it). A guesser gets this many refusals per window and is then
# answered 429 for the rest of the window without any token being checked, so the service
# token (or any token) cannot be brute-forced at line rate. A successful request never counts.
AUTH_FAILURE_LIMIT = 30
AUTH_FAILURE_WINDOW_SECONDS = 60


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
# HANGAR_AGENT_AUTH=platform: the same answer for every refused bearer (an issued token, valid or
# not, is refused exactly like an unknown one); it depends on the mode only.
PLATFORM_INVALID_TOKEN_ACTION = (
    "Agent access to this Hangar is managed by the authenticating platform in front of it: "
    "connect the agent through that platform, not to Hangar directly."
)


def invalid_token_action(settings: Settings) -> str:
    """The action of the generic 401 under the current agent auth mode."""
    if settings.agent_auth is AgentAuthMode.platform:
        return PLATFORM_INVALID_TOKEN_ACTION
    return INVALID_TOKEN_ACTION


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

    def check(self, key: str, now: float | None = None, limit: int | None = None) -> int | None:
        """Record one hit; return seconds to wait when over budget, else None. ``limit``
        overrides the default budget for this key (the service token has its own)."""
        now = time.monotonic() if now is None else now
        budget = self.limit if limit is None else limit
        w = self._windows.setdefault(key, _Window())
        while w.hits and now - w.hits[0] >= self.window:
            w.hits.popleft()
        if len(w.hits) >= budget:
            return max(1, int(self.window - (now - w.hits[-budget])) + 1)
        w.hits.append(now)
        return None

    def reset(self) -> None:
        self._windows.clear()


limiter = RateLimiter()


class FailureLimiter:
    """Sliding-window budget of FAILED authentications per peer (process-local).

    Unlike :class:`RateLimiter`, looking does not count: :meth:`blocked` is asked before the
    token is checked and :meth:`record` is called only when the check failed, so successful
    requests never use the budget. Keys whose window has emptied are dropped, so the table
    stays small however many addresses a guesser uses.
    """

    _PRUNE_AT = 4096

    def __init__(
        self, limit: int = AUTH_FAILURE_LIMIT, window: float = AUTH_FAILURE_WINDOW_SECONDS
    ) -> None:
        self.limit = limit
        self.window = window
        self._windows: dict[str, deque[float]] = {}

    def _trim(self, hits: deque[float], now: float) -> None:
        while hits and now - hits[0] >= self.window:
            hits.popleft()

    def blocked(self, key: str, now: float | None = None) -> int | None:
        """Seconds to wait when ``key`` has used its failure budget, else None (records nothing)."""
        now = time.monotonic() if now is None else now
        hits = self._windows.get(key)
        if hits is None:
            return None
        self._trim(hits, now)
        if not hits:
            del self._windows[key]
            return None
        if len(hits) >= self.limit:
            return max(1, int(self.window - (now - hits[0])) + 1)
        return None

    def record(self, key: str, now: float | None = None) -> None:
        """Count one failed authentication from ``key``."""
        now = time.monotonic() if now is None else now
        if key not in self._windows and len(self._windows) >= self._PRUNE_AT:
            for k in list(self._windows):
                self._trim(self._windows[k], now)
                if not self._windows[k]:
                    del self._windows[k]
            # Still full of live windows (thousands of addresses failing at once): forget the
            # oldest half rather than grow without bound or prune on every request.
            if len(self._windows) >= self._PRUNE_AT:
                for k in list(self._windows)[: self._PRUNE_AT // 2]:
                    del self._windows[k]
        self._windows.setdefault(key, deque()).append(now)

    def reset(self) -> None:
        self._windows.clear()


auth_failure_limiter = FailureLimiter()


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
        return await _service_principal(session, settings), "ok"
    if settings.agent_auth is AgentAuthMode.platform:
        # The platform in front of Hangar owns agent identity: no issued token is honoured, and
        # none is even looked up, so an issued token (valid or not) and an unknown bearer get
        # the same refusal by the same path.
        return None, "platform_managed"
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
    # Compare fixed-length SHA-256 digests, so the time taken says nothing about the configured
    # value's length (compare_digest on the raw values returns early on a length mismatch).
    # Bytes, not str: a presented header may hold any character.
    return hmac.compare_digest(
        hashlib.sha256(token.encode()).digest(), hashlib.sha256(configured.encode()).digest()
    )


async def _service_principal(session: AsyncSession, settings: Settings) -> AgentPrincipal:
    """The service token's principal: its stored scope over the connections that exist NOW.

    The scope (``services/service_token_scope.py``: every connection or a chosen list, and
    whether it may verify) and the connection list are read on every request, so a change on
    the Providers screen, or a connection added or removed, applies on the next call. The
    narrowing is the principal's ``connection_ids`` — the path every agent route and MCP tool
    already applies to an issued token. Repositories are not narrowed.
    """
    from sqlalchemy import select

    from hangar.persistence.models import ConnectionRow
    from hangar.services import service_token_scope

    scope = await service_token_scope.resolve(session, settings)
    ids = (await session.execute(select(ConnectionRow.id).order_by(ConnectionRow.id))).scalars()
    return AgentPrincipal(
        token_id=SERVICE_TOKEN_ID,
        token_name=SERVICE_TOKEN_NAME,
        scopes=scope.scopes(),
        connection_ids=scope.narrow(list(ids)),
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
    honoured right now: the agent channel is on, Hangar issues and honours agent tokens
    (``HANGAR_AGENT_AUTH=tokens``), and the token is not revoked, not expired, issued under the
    current access mode and its issuer is still admitted. ``suspended`` marks a token that would
    be honoured but for the channel being off (``channel_open`` false) or platform-managed agent
    auth; ``suspended_reason`` says which (platform first: it outlasts a switch)."""
    now = now or datetime.now(UTC)
    mode = settings.access_mode
    usable = (
        row.revoked_at is None
        and _aware(row.expires_at) > now
        and mode is not None
        and row.issued_access_mode == mode.value
        and issuer_still_admitted(row, settings)
    )
    platform = settings.agent_auth is AgentAuthMode.platform
    suspended = usable and (platform or not channel_open)
    reason = TokenSuspension.platform_managed if platform else TokenSuspension.agent_access_off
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
        active=usable and channel_open and not platform,
        suspended=suspended,
        suspended_reason=reason if suspended else None,
    )
