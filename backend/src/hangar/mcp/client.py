"""A bounded MCP-over-HTTP client of Hangar's ``/mcp`` endpoint, for ``hangar-fix`` (spec 016).

``hangar-fix`` (spec 010) calls the same MCP tools an agent's MCP client calls, over the same
endpoint, so it exercises exactly the server path agents use. It speaks the stateless,
JSON-response form of MCP streamable HTTP: one JSON-RPC message per POST.

Bounds (unchanged from the spec-008 adapter): one fixed endpoint, a 30 s timeout per call, no
retries, no redirects, a 256 KiB response cap. The token is sent only as an ``Authorization: Bearer``
header to the configured Hangar URL — never in a URL — and never appears in an error message.
An HTTP refusal (401 ``invalid_token``, 403 ``agent_access_disabled``/``untrusted_peer``, 429
``rate_limited``) keeps Hangar's structured agent error.

This module imports no server code: it runs on the agent's machine.
"""

from __future__ import annotations

import ipaddress
import itertools
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from hangar import __version__
from hangar.agent_contract import AgentError, AgentErrorCode

MCP_ENDPOINT = "/mcp"
PROTOCOL_VERSION = "2025-06-18"
TIMEOUT_SECONDS = 30.0
MAX_RESPONSE_BYTES = 256 * 1024
_TOKEN_SHAPE = re.compile(r"^hgr_at_[0-9a-f]{12}_[A-Za-z0-9_-]{43}$")


class ConfigError(Exception):
    """The client cannot start; the message names what to fix (never the token)."""


class ToolError(Exception):
    """A failure to report as a structured agent error ``{code, message, action}``."""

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
class ClientConfig:
    url: str  # Hangar's base URL, without the /mcp suffix
    token: str = field(repr=False)
    verify: bool | str = True

    @property
    def endpoint(self) -> str:
        return self.url + MCP_ENDPOINT


def _is_loopback(host: str) -> bool:
    if host in {"localhost", "localhost.localdomain"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def load_config(env: Mapping[str, str] | None = None) -> ClientConfig:
    """Read ``HANGAR_MCP_URL`` / ``HANGAR_MCP_TOKEN[_FILE]`` / ``HANGAR_MCP_CA_BUNDLE``.

    ``HANGAR_MCP_URL`` is Hangar's URL (``https://hangar.lan``); the MCP endpoint URL itself
    (``https://hangar.lan/mcp``) is accepted too.
    """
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
    if url.endswith(MCP_ENDPOINT):
        url = url[: -len(MCP_ENDPOINT)]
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
    return ClientConfig(url=url, token=token, verify=verify)


class HangarMcpClient:
    """One client per ``hangar-fix`` step. Initializes once, then lists or calls tools."""

    def __init__(self, config: ClientConfig, transport: httpx.AsyncBaseTransport | None = None):
        self._config = config
        self._ids = itertools.count(1)
        self._protocol: str | None = None
        self._client = httpx.AsyncClient(
            timeout=TIMEOUT_SECONDS,
            verify=config.verify,
            transport=transport,
            follow_redirects=False,
            headers={
                "Authorization": f"Bearer {config.token}",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "User-Agent": f"hangar-fix/{__version__}",
            },
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """POST one JSON-RPC message; return the parsed answer (None for 202). Never retried."""
        headers = {"MCP-Protocol-Version": self._protocol} if self._protocol else {}
        try:
            async with self._client.stream(
                "POST", self._config.endpoint, json=message, headers=headers
            ) as resp:
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise _err(
                            AgentErrorCode.response_too_large,
                            "Hangar's response exceeded the client's 256 KiB limit.",
                            "Narrow the request (e.g. a smaller page limit).",
                        )
                status = resp.status_code
        except httpx.TimeoutException as exc:
            raise _err(
                AgentErrorCode.hangar_unreachable,
                f"Hangar did not answer within {int(TIMEOUT_SECONDS)} seconds.",
                "Try again later; the client does not retry on its own.",
            ) from exc
        except httpx.HTTPError as exc:
            raise _err(
                AgentErrorCode.hangar_unreachable,
                f"Could not reach Hangar ({type(exc).__name__}).",
                "Check HANGAR_MCP_URL and that Hangar is running and reachable.",
            ) from exc
        if status == 202 and not body:
            return None
        try:
            data = json.loads(bytes(body)) if body else None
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
                action="Check that HANGAR_MCP_URL points at Hangar (through its proxy), that "
                "the proxy routes /mcp to Hangar, and that the agent channel is enabled.",
            ).model_dump(mode="json", exclude_none=True),
            status,
        )

    async def _request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": next(self._ids), "method": method}
        if params is not None:
            message["params"] = params
        data = await self._post(message)
        result = data.get("result") if data else None
        if not isinstance(result, dict):
            error = data.get("error") if data else None
            text = error.get("message") if isinstance(error, dict) else None
            raise _err(
                AgentErrorCode.unexpected_response,
                f"Hangar's MCP endpoint did not answer {method}"
                + (f": {str(text)[:200]}" if text else "."),
                "Update hangar-fix to the version matching the Hangar server.",
            )
        return result

    async def initialize(self) -> dict[str, Any]:
        result = await self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "hangar-fix", "version": __version__},
            },
        )
        self._protocol = str(result.get("protocolVersion") or PROTOCOL_VERSION)
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return result

    async def _ready(self) -> None:
        if self._protocol is None:
            await self.initialize()

    async def list_tools(self) -> list[dict[str, Any]]:
        await self._ready()
        tools = (await self._request("tools/list")).get("tools")
        return [t for t in tools or [] if isinstance(t, dict)]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        """Return ``(is_error, structured_content)`` for one ``tools/call``."""
        await self._ready()
        result = await self._request("tools/call", {"name": name, "arguments": arguments})
        structured = result.get("structuredContent")
        if not isinstance(structured, dict):
            raise _err(
                AgentErrorCode.unexpected_response,
                "Hangar's tool result carried no structured content.",
                "Update hangar-fix to the version matching the Hangar server.",
            )
        return bool(result.get("isError")), structured
