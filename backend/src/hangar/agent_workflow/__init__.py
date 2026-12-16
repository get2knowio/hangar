"""``hangar-fix``: the operator-invoked agent fix workflow (spec 010).

An agent-side helper, installed with the ``hangar`` package. It performs and enforces the
mechanical half of the workflow in ``instructions.md`` — mode, isolation, remote resolution,
evidence freshness, classification, change control, validation, publication gates, duplicate
detection, reports and post-merge verification — and reaches Hangar only through the merged
read-only MCP tools at Hangar's ``/mcp`` endpoint (spec 016), unchanged. It never calls Hangar's
opt-in write tool (spec 012), opens its PR with the agent's own provider access, and never
merges. Nothing it writes lives in the target checkout.
"""
