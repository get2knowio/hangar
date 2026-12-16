"""Hangar's MCP server for coding agents, served in-app at ``POST /mcp`` (specs 008, 016).

- ``tools``  — the ``TOOLS`` registry: the single source of tool definitions and handlers.
- ``server`` — the MCP server: scope-filtered ``tools/list``, scope-checked ``tools/call``.
- ``http``   — the ``/mcp`` endpoint: the SDK's stateless streamable-HTTP transport, bounded.
- ``client`` — the agent-side MCP-over-HTTP client ``hangar-fix`` uses (no server code).

Authentication is not here: ``ForwardAuthMiddleware`` admits ``/mcp`` only with a valid agent token,
exactly as it admits ``/api/v1/agent/``. See ``docs/agent-mcp.md``.
"""
