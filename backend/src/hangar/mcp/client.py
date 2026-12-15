"""Bounded HTTP client from the stdio adapter to Hangar's agent surface (spec 008).

Bounds (FR-021): one fixed set of agent paths, a 30 s timeout per call, no retries, and a
256 KiB response cap. Path parameters come from the model, so each is validated and
percent-encoded before it is placed in a URL — an identifier can never walk out of
``/api/v1/agent/`` into another Hangar route. The token is sent only as an Authorization
header to the configured Hangar URL and never appears in an error message.
"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from hangar.agent_contract import AgentError, AgentErrorCode

AGENT_BASE = "/api/v1/agent"
TIMEOUT_SECONDS = 30.0
MAX_RESPONSE_BYTES = 256 * 1024
_TOKEN_SHAPE = re.compile(r"^hgr_at_[0-9a-f]{12}_[A-Za-z0-9_-]{43}$")
_IDENT = re.compile(r"^[A-Za-z0-9._~:@+-]{1,128}$")


class ConfigError(Exception):
    """The adapter cannot start; the message names what to fix (never the token)."""


class ToolError(Exception):
    """A failure to report to the agent as an ``isError`` tool result."""

    def __init__(self, error: dict[str, Any], status: int | None = None) -> None:
        super().__init__(error.get("message", ""))
        self.error = error
        self.status = status


def _err(code: AgentErrorCode, message: str, action: str) -> ToolError:
    return ToolError(
        AgentError(code=code, message=message, action=action).model_dump(
            mode="json", exclude_none=True
        )
    )


@dataclass(slots=True)
class AdapterConfig:
    url: str
    token: str = field(repr=False)
    verify: bool | str = True


def _is_loopback(host: str) -> bool:
    if host in {"localhost", "localhost.localdomain"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def load_config(env: Mapping[str, str] | None = None) -> AdapterConfig:
    env = os.environ if env is None else env
    url = (env.get("HANGAR_MCP_URL") or "").strip().rstrip("/")
    if not url:
        raise ConfigError("HANGAR_MCP_URL is not set (the Hangar URL, e.g. https://hangar.lan).")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in {"https", "http"} or not host:
        raise ConfigError("HANGAR_MCP_URL must be an https:// URL.")
    if parts.scheme == "http" and not _is_loopback(host):
        raise ConfigError(
            "HANGAR_MCP_URL uses http:// for a non-loopback host; the agent token would cross "
            "the network in clear text. Use https://."
        )
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ConfigError("HANGAR_MCP_URL must not carry credentials, a query or a fragment.")
    token = (env.get("HANGAR_MCP_TOKEN") or "").strip()
    token_file = (env.get("HANGAR_MCP_TOKEN_FILE") or "").strip()
    if not token and token_file:
        try:
            token = Path(token_file).read_text().strip()
        except OSError as exc:
            raise ConfigError(
                f"HANGAR_MCP_TOKEN_FILE could not be read ({type(exc).__name__})."
            ) from exc
    if not token:
        raise ConfigError("Set HANGAR_MCP_TOKEN or HANGAR_MCP_TOKEN_FILE to an agent token.")
    if not _TOKEN_SHAPE.match(token):
        raise ConfigError("The agent token is not in Hangar's format (hgr_at_…).")
    verify: bool | str = True
    ca = (env.get("HANGAR_MCP_CA_BUNDLE") or "").strip()
    if ca:
        if not Path(ca).is_file():
            raise ConfigError("HANGAR_MCP_CA_BUNDLE does not point to a readable file.")
        verify = ca
    return AdapterConfig(url=url, token=token, verify=verify)


def segment(value: str, what: str) -> str:
    """Validate and percent-encode one path segment taken from tool arguments."""
    if not isinstance(value, str) or not _IDENT.match(value) or value in {".", ".."}:
        raise _err(
            AgentErrorCode.invalid_arguments,
            f"{what} is not a valid Hangar identifier.",
            f"Use the {what} exactly as Hangar returned it.",
        )
    return quote(value, safe="")


class HangarAgentClient:
    def __init__(self, config: AdapterConfig, transport: httpx.AsyncBaseTransport | None = None):
        self._config = config
        self._client = httpx.AsyncClient(
            base_url=config.url,
            timeout=TIMEOUT_SECONDS,
            verify=config.verify,
            transport=transport,
            follow_redirects=False,
            headers={
                "Authorization": f"Bearer {config.token}",
                "Accept": "application/json",
                "User-Agent": "hangar-mcp",
            },
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """One bounded call to ``/api/v1/agent{path}``. Never retried."""
        url = AGENT_BASE + path
        try:
            async with self._client.stream(
                method,
                url,
                json=json,
                params={k: v for k, v in (params or {}).items() if v is not None},
            ) as resp:
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise _err(
                            AgentErrorCode.response_too_large,
                            "Hangar's response exceeded the adapter's 256 KiB limit.",
                            "Narrow the request (e.g. a smaller page limit).",
                        )
                status = resp.status_code
        except httpx.TimeoutException as exc:
            raise _err(
                AgentErrorCode.hangar_unreachable,
                f"Hangar did not answer within {int(TIMEOUT_SECONDS)} seconds.",
                "Try again later; the adapter does not retry on its own.",
            ) from exc
        except httpx.HTTPError as exc:
            raise _err(
                AgentErrorCode.hangar_unreachable,
                f"Could not reach Hangar ({type(exc).__name__}).",
                "Check HANGAR_MCP_URL and that Hangar is running and reachable.",
            ) from exc
        try:
            import json as _json

            data = _json.loads(bytes(body)) if body else None
        except ValueError:
            data = None
        if 200 <= status < 300 and isinstance(data, dict):
            return data
        detail = data.get("detail") if isinstance(data, dict) else None
        if isinstance(detail, dict) and "code" in detail:
            raise ToolError(detail, status)
        raise ToolError(
            AgentError(
                code=AgentErrorCode.unexpected_response,
                message=f"Hangar answered HTTP {status} without an agent error body.",
                action="Check that HANGAR_MCP_URL points at Hangar (through its proxy) and that "
                "the agent channel is enabled.",
            ).model_dump(mode="json", exclude_none=True),
            status,
        )

    # ------------------------------------------------------------------ endpoints
    async def whoami(self) -> dict[str, Any]:
        return await self.request("GET", "/whoami")

    async def resolve(self, remote_url: str, connection_id: str | None) -> dict[str, Any]:
        return await self.request(
            "POST", "/resolve", json={"remote_url": remote_url, "connection_id": connection_id}
        )

    async def findings(
        self,
        connection_id: str,
        repo_id: str,
        *,
        determinations: list[str] | None,
        cursor: str | None,
        limit: int,
    ) -> dict[str, Any]:
        c, r = segment(connection_id, "connection_id"), segment(repo_id, "repo_id")
        return await self.request(
            "GET",
            f"/repos/{c}/{r}/findings",
            params={
                "determinations": ",".join(determinations) if determinations else None,
                "cursor": cursor,
                "limit": limit,
            },
        )

    async def plan(
        self, connection_id: str, repo_id: str, check_id: str, evaluation_id: str
    ) -> dict[str, Any]:
        c, r = segment(connection_id, "connection_id"), segment(repo_id, "repo_id")
        k = segment(check_id, "check_id")
        return await self.request(
            "GET", f"/repos/{c}/{r}/checks/{k}/plan", params={"evaluation_id": evaluation_id}
        )

    async def verify(
        self,
        connection_id: str,
        repo_id: str,
        check_ids: list[str],
        expected_revision: str | None,
    ) -> dict[str, Any]:
        c, r = segment(connection_id, "connection_id"), segment(repo_id, "repo_id")
        return await self.request(
            "POST",
            f"/repos/{c}/{r}/verifications",
            json={"check_ids": check_ids, "expected_revision": expected_revision},
        )

    async def poll(self, verification_id: str) -> dict[str, Any]:
        v = segment(verification_id, "verification_id")
        return await self.request("GET", f"/verifications/{v}")
