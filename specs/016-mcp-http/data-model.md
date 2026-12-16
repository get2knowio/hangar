# Data model: spec 016

No persistence change and no migration. Alembic head stays `b1c2d3e4f5a6`.

| Entity | Change |
|---|---|
| `AgentTokenRow` / `AgentPrincipal` | unchanged; the only credential accepted on `/mcp` |
| `AgentVerificationRow` | unchanged; rows created by `hangar_verify_fix` are the same rows the REST endpoint creates (`requested_by` = token id) |
| `ToolSpec` (in-memory) | `handler` signature becomes `(ToolContext, input) -> dict`; all other fields unchanged |
| `ToolContext` (new, in-memory) | `session: AsyncSession`, `principal: AgentPrincipal` |
