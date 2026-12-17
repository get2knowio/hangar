"""The running app and the OpenAPI contract describe the same operations (spec 005 FR-006).

``specs/001-fleet-control-plane/contracts/openapi.yaml`` is the typed boundary the frontend
types are generated from (CI checks that generation separately). This test pins the other
half: every contract operation exists in the app, and every app operation is in the contract
unless it is one of the reasoned exceptions below. Routes registered with
``include_in_schema=False`` count: they are still served.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from fastapi.routing import APIRoute

from hangar.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT = REPO_ROOT / "specs" / "001-fleet-control-plane" / "contracts" / "openapi.yaml"
METHODS = {"get", "post", "put", "patch", "delete"}
# The OIDC endpoints are served at the root, not under the contract's /api/v1 server URL
# (frontend/src/lib/api.ts calls /auth/info directly). Contract paths under this prefix are
# therefore compared without the server prefix.
ROOT_SERVED_PREFIX = "/auth/"

# App operations deliberately NOT part of the SPA contract, each with its reason.
EXCEPTIONS = {
    # Provider-facing webhook receiver, HMAC-authenticated; the SPA never calls it.
    ("POST", "/api/v1/webhooks/{connection_id}"),
    # OIDC browser redirects (the IdP round trip); navigated to, never fetched by the client.
    ("GET", "/auth/login"),
    ("GET", "/auth/callback"),
}


def _contract_ops() -> set[tuple[str, str]]:
    doc = yaml.safe_load(CONTRACT.read_text())
    prefix = doc["servers"][0]["url"].rstrip("/")
    return {
        (method.upper(), path if path.startswith(ROOT_SERVED_PREFIX) else prefix + path)
        for path, item in doc["paths"].items()
        for method in item
        if method in METHODS
    }


def _walk(routes: Any, prefix: str = "") -> set[tuple[str, str, bool]]:
    """(method, path, in_schema) for every served API route, hidden ones included.

    FastAPI flattens included routers into ``APIRoute`` objects in older releases and nests
    them (``original_router`` + ``include_context.prefix``) in newer ones; both are walked.
    """
    found: set[tuple[str, str, bool]] = set()
    for route in routes:
        if isinstance(route, APIRoute):
            found |= {
                (m, prefix + route.path, bool(route.include_in_schema))
                for m in route.methods
                if m.lower() in METHODS
            }
        elif hasattr(route, "original_router"):
            ctx = getattr(route, "include_context", None)
            found |= _walk(
                route.original_router.routes, prefix + (getattr(ctx, "prefix", "") or "")
            )
    return found


def _served() -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    app = create_app()
    walked = _walk(app.routes)
    schema = {
        (m.upper(), path)
        for path, item in app.openapi()["paths"].items()
        for m in item
        if m in METHODS
    }
    # Guard against a silent pass if FastAPI's router internals change shape: the walk must
    # find exactly the operations FastAPI itself publishes, plus the hidden ones.
    assert {(m, p) for m, p, shown in walked if shown} == schema
    api = {(m, p) for m, p, _ in walked if p.startswith(("/api/v1/", ROOT_SERVED_PREFIX))}
    return api, schema


def test_every_contract_operation_is_served() -> None:
    served, _ = _served()
    missing = _contract_ops() - served
    assert not missing, f"contract operations the app does not serve: {sorted(missing)}"


def test_every_app_operation_is_in_the_contract() -> None:
    served, _ = _served()
    extra = served - _contract_ops() - EXCEPTIONS
    assert not extra, f"app operations missing from the contract: {sorted(extra)}"


def test_exceptions_are_real_and_not_in_the_contract() -> None:
    served, _ = _served()
    assert EXCEPTIONS <= served
    assert not EXCEPTIONS & _contract_ops()


class _StrictLoader(yaml.SafeLoader):
    """A YAML loader that refuses a duplicated mapping key (PyYAML keeps the last silently)."""


def _no_duplicates(loader: _StrictLoader, node: yaml.MappingNode, deep: bool = False) -> Any:
    seen: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        assert key not in seen, f"duplicated key {key!r} at line {key_node.start_mark.line + 1}"
        seen.add(key)
    return loader.construct_mapping(node, deep=deep)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_duplicates)


def test_the_contract_has_no_duplicated_keys() -> None:
    """Regression (spec 009): a schema defined twice parsed here (last one wins) but broke
    ``npm run gen:api``, whose YAML parser rejects duplicate keys."""
    yaml.load(CONTRACT.read_text(), Loader=_StrictLoader)  # noqa: S506 - SafeLoader subclass


def _schema(name: str) -> dict[str, Any]:
    return dict(yaml.safe_load(CONTRACT.read_text())["components"]["schemas"][name])


def test_every_access_warning_code_is_in_the_contract() -> None:
    """Regression (#210 sweep): ``agent-access`` and ``agent-fix-pr`` were emitted by the
    posture but missing from the ``AccessWarning`` enum the frontend types are generated from.
    Codes are read from the source so a new warning cannot be added without the contract."""
    import re

    import hangar.auth.posture as posture

    source = Path(posture.__file__).read_text()
    emitted = set(re.findall(r'\badd\(\s*"([a-z0-9-]+)"', source))
    assert "unreadable-credentials" in emitted  # the scan itself works
    enum = set(_schema("AccessWarning")["properties"]["code"]["enum"])
    assert emitted <= enum, f"warning codes missing from the contract: {sorted(emitted - enum)}"


def test_credential_states_match_the_contract() -> None:
    """The card's ``credential_status`` and the posture's ``credentials`` counts name the same
    states as the code (#210 added ``rejected``)."""
    from typing import get_args

    from hangar.services.connections import CredentialStatus

    states = set(get_args(CredentialStatus))
    card = _schema("ConnectionCard")["properties"]["credential_status"]["enum"]
    assert set(card) == states
    counts = _schema("AccessPosture")["properties"]["credentials"]
    assert set(counts["required"]) == states == set(counts["properties"])
