"""Hangar access for the workflow: the merged read-only MCP tools, called unchanged.

Every call goes through the stdio adapter's own dispatcher (``hangar.mcp.server.call``) with the
adapter's own client and configuration, so arguments and responses are validated exactly as in an
agent's MCP session and only the read tools listed below can be reached. The workflow opens its
PR with the agent's own provider access and never asks Hangar to write; ``tool`` refuses any
name outside ``READ_TOOLS``, including the adapter's optional write tool (spec 012).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from hangar.mcp.client import HangarAgentClient, load_config
from hangar.mcp.server import call

READ_TOOLS = frozenset(
    {"hangar_resolve_repo", "hangar_list_findings", "hangar_get_fix_plan", "hangar_verify_fix"}
)


class HangarError(Exception):
    """Hangar (or the adapter) answered with an agent error."""

    def __init__(self, tool: str, error: Mapping[str, Any]) -> None:
        self.tool = tool
        self.error = dict(error)
        self.code = str(error.get("code", "unknown"))
        retry = error.get("retry_after_seconds")
        tail = f" (retry after {retry} s)" if retry is not None else ""
        super().__init__(
            f"{tool}: {self.code}: {error.get('message', '')} Next: {error.get('action', '')}{tail}"
        )

    @property
    def candidates(self) -> list[dict[str, Any]]:
        return list(self.error.get("candidates") or [])


class Tools:
    """One adapter client for one CLI step; records the tool names it called."""

    def __init__(self, client: HangarAgentClient) -> None:
        self.client = client
        self.calls: list[str] = []

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Tools:
        return cls(HangarAgentClient(load_config(env)))

    async def aclose(self) -> None:
        await self.client.aclose()

    async def whoami_tools(self) -> set[str]:
        who = await self.client.whoami()
        return set(who.get("tools") or [])

    async def tool(self, name: str, **arguments: Any) -> dict[str, Any]:
        if name not in READ_TOOLS:  # defence in depth: the workflow only reads and verifies
            raise HangarError(
                name,
                {"code": "unknown_tool", "message": "not a read tool", "action": "do not call"},
            )
        self.calls.append(name)
        result = await call(
            self.client, name, {k: v for k, v in arguments.items() if v is not None}
        )
        data = result.structuredContent or {}
        if result.isError:
            raise HangarError(name, data)
        return dict(data)
