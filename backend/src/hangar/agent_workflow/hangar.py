"""Hangar access for the workflow: the merged read-only MCP tools, called unchanged.

Every call is an MCP ``tools/call`` to Hangar's ``/mcp`` endpoint (spec 016), the same endpoint and
server path an agent's MCP client uses, so arguments are validated and scope is enforced by Hangar
exactly as in an agent's MCP session. Only the read tools below can be reached from here: the
workflow opens its PR with the agent's own provider access and never asks Hangar to write, and
``tool`` refuses any name outside ``READ_TOOLS``, including the opt-in write tool (spec 012).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from hangar.mcp.client import HangarMcpClient, ToolError, load_config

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
    """One MCP client for one CLI step; records the tool names it called."""

    def __init__(self, client: HangarMcpClient) -> None:
        self.client = client
        self.calls: list[str] = []

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Tools:
        return cls(HangarMcpClient(load_config(env)))

    async def aclose(self) -> None:
        await self.client.aclose()

    async def whoami_tools(self) -> set[str]:
        """The tools Hangar lists for this token (``tools/list`` is filtered by its scopes)."""
        try:
            listed = await self.client.list_tools()
        except ToolError as exc:  # e.g. invalid_token: a structured stop, never a traceback
            raise HangarError("tools/list", exc.error) from exc
        return {str(t.get("name")) for t in listed}

    async def tool(self, name: str, **arguments: Any) -> dict[str, Any]:
        if name not in READ_TOOLS:  # defence in depth: the workflow only reads and verifies
            raise HangarError(
                name,
                {"code": "unknown_tool", "message": "not a read tool", "action": "do not call"},
            )
        self.calls.append(name)
        try:
            is_error, data = await self.client.call_tool(
                name, {k: v for k, v in arguments.items() if v is not None}
            )
        except ToolError as exc:  # an HTTP-level refusal (401/403/429) or transport failure
            raise HangarError(name, exc.error) from exc
        if is_error:
            raise HangarError(name, data)
        return dict(data)
