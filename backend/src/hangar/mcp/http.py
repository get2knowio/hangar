"""``POST /mcp``: the MCP streamable-HTTP endpoint served by the Hangar app (spec 016).

The endpoint is an ASGI app mounted at the exact path ``/mcp`` before the SPA catch-all. It never
authenticates anything itself: ``ForwardAuthMiddleware`` admits a request on the agent branch, with
a valid agent token, before routing reaches this module (``auth/agent_tokens.is_agent_path``).

Transport: the MCP SDK's ``StreamableHTTPSessionManager`` in **stateless JSON-response** mode. Each
POST carries one JSON-RPC message and gets one JSON answer; there is no ``Mcp-Session-Id``, no
server-held session that could outlive a revoked token, and no SSE stream. Bounds:

- POST only — ``GET`` (a standalone SSE stream) and ``DELETE`` (session termination) mean nothing
  without sessions and answer 405;
- a request carrying ``Origin`` is refused (403): agent clients do not send one, the SPA never calls
  ``/mcp``, and the MCP transport requires origin validation against DNS rebinding;
- request bodies are capped at :data:`MAX_REQUEST_BYTES` by the SDK (413); a JSON-RPC batch is not a
  single message and is refused by the SDK (400);
- tool results are capped in ``hangar.mcp.server`` and every POST is charged to the token's request
  budget by the middleware.
"""

from __future__ import annotations

from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from hangar.agent_contract import AgentErrorCode
from hangar.auth.agent_tokens import agent_error_response
from hangar.mcp.server import build_server

MAX_REQUEST_BYTES = 64 * 1024


def create_session_manager() -> StreamableHTTPSessionManager:
    """A fresh SDK manager (one per app: ``run()`` may be entered only once per instance)."""
    return StreamableHTTPSessionManager(
        build_server(),
        json_response=True,
        stateless=True,
        max_request_body_size=MAX_REQUEST_BYTES,
    )


class McpEndpoint:
    """The ASGI app behind ``/mcp``."""

    def __init__(self, manager: StreamableHTTPSessionManager) -> None:
        self.manager = manager

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # pragma: no cover - the route is HTTP-only
            return
        if scope.get("method") != "POST":
            await Response(
                "Hangar's MCP endpoint accepts POST only (stateless streamable HTTP).",
                status_code=405,
                headers={"Allow": "POST"},
                media_type="text/plain",
            )(scope, receive, send)
            return
        if any(name.lower() == b"origin" for name, _ in scope.get("headers", [])):
            await agent_error_response(
                403,
                AgentErrorCode.untrusted_peer,
                "Hangar's MCP endpoint does not accept requests from a web browser (an Origin "
                "header was sent).",
                "Call /mcp from an MCP client such as Claude Code or Codex, not from a web page.",
            )(scope, receive, send)
            return
        await self.manager.handle_request(scope, receive, send)
