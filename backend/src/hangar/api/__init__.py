"""FastAPI routers — the OpenAPI surface (one module per screen domain)."""

from fastapi import APIRouter

from hangar.api import (
    agent,
    agent_tokens,
    applicability,
    bulk,
    catalog,
    fleet,
    providers,
    repos,
    system,
)
from hangar.providers.github.app_flow import router as github_app_router

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(system.router)
api_router.include_router(fleet.router)
api_router.include_router(catalog.router)
# Spec 018: operator applicability overrides (operator-only; not on the agent surface).
api_router.include_router(applicability.router)
api_router.include_router(providers.router)
api_router.include_router(repos.router)
# Spec 011: safe bulk remediation (plan → confirm → execute, durable history).
api_router.include_router(bulk.router)
# Spec 008: operator token management (normal access) and the agent-token-only surface.
api_router.include_router(agent_tokens.router)
api_router.include_router(agent.router)
# One-click "Connect with GitHub" manifest+install flow (#25). Under /api/v1 → behind the
# access-control middleware; the operator is already logged in when they start it.
api_router.include_router(github_app_router)

__all__ = ["api_router"]
