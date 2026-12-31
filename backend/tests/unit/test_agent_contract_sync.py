"""The agent schemas in openapi.yaml are exactly the server's Pydantic models (spec 008 FR-022).

The agent surface's request/response bodies are defined once, in ``hangar.agent_contract``;
the SPA types and the MCP tool schemas both derive from them. This pins the contract document
to those models so the frontend's generated types cannot drift from what the server sends.
Shared enums/objects that already existed in the contract (``Determination``,
``UnknownReason``, ``UnmeasuredReason``, ``ScoreBreakdown``) keep their hand-written
definitions; their enum values are compared here instead.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic.json_schema import models_json_schema

from hangar import agent_contract as c

CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "specs"
    / "001-fleet-control-plane"
    / "contracts"
    / "openapi.yaml"
)
REQUESTS = [
    c.IssueTokenBody,
    c.ResolveBody,
    c.VerifyBody,
    c.OpenFixPrBody,
    c.AgentAccessUpdate,
    c.ServiceTokenScopeUpdate,
]
RESPONSES = [
    c.AgentTokenList,
    c.IssuedToken,
    c.RevokedToken,
    c.AgentAccessSetting,
    c.AgentWhoami,
    c.ResolveResult,
    c.FindingsPage,
    c.FixPlan,
    c.Verification,
    c.FixPrResult,
    c.AgentError,
]
SHARED = {"Determination", "UnknownReason", "UnmeasuredReason", "ScoreBreakdown"}


def _strip_titles(o: Any) -> Any:
    if isinstance(o, dict):
        return {k: _strip_titles(v) for k, v in o.items() if k != "title"}
    if isinstance(o, list):
        return [_strip_titles(v) for v in o]
    return o


def agent_component_schemas() -> dict[str, Any]:
    """The component schemas the agent endpoints need, as the server generates them."""
    _, defs = models_json_schema(
        [(m, "validation") for m in REQUESTS] + [(m, "serialization") for m in RESPONSES],
        ref_template="#/components/schemas/{model}",
    )
    return _strip_titles(defs["$defs"])


def test_agent_schemas_in_the_contract_match_the_server_models() -> None:
    doc = yaml.safe_load(CONTRACT.read_text())
    schemas = doc["components"]["schemas"]
    generated = agent_component_schemas()
    for name, schema in generated.items():
        if name in SHARED:
            continue
        assert name in schemas, f"{name} missing from openapi.yaml"
        assert schemas[name] == schema, f"{name} drifted from hangar.agent_contract"
    for name in ("Determination", "UnknownReason", "UnmeasuredReason"):
        assert schemas[name]["enum"] == generated[name]["enum"], name
    assert set(schemas["ScoreBreakdown"]["properties"]) == set(
        generated["ScoreBreakdown"]["properties"]
    )


def test_every_agent_operation_names_its_typed_bodies() -> None:
    doc = yaml.safe_load(CONTRACT.read_text())
    agent_ops = {
        (m, p): op
        for p, item in doc["paths"].items()
        if p.startswith(("/agent/", "/access/agent-tokens", "/access/agent-access"))
        for m, op in item.items()
    }
    assert len(agent_ops) == 13
    for (method, path), op in agent_ops.items():
        ok = next(code for code in op["responses"] if code.startswith("2"))
        ref = op["responses"][ok]["content"]["application/json"]["schema"]["$ref"]
        assert ref.startswith("#/components/schemas/"), (method, path)
        if path.startswith("/agent/"):
            assert "AgentProblem" in str(op["responses"]), (method, path)
