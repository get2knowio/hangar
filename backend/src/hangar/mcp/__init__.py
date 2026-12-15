"""``hangar-mcp`` — the local stdio MCP adapter for coding agents (spec 008).

It runs on the agent's machine, speaks MCP over stdio, and calls Hangar's agent surface
(``/api/v1/agent/…``) with an operator-issued agent token. It holds no provider credential
and exposes only the read-only tools the token's scopes allow. See ``docs/agent-mcp.md``.
"""
