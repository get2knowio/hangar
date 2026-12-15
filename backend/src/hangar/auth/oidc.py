"""OIDC client wiring (Constitution III — app-native login, fail-closed).

Hangar acts as a **confidential OIDC client** in ``oidc`` access mode: it runs the
Authorization-Code-with-PKCE flow against the operator's own identity provider (Authentik,
Keycloak, …) and establishes a signed session cookie. All token/JWKS/ID-token validation is
delegated to **Authlib** — Hangar never hand-rolls JWT or JWKS crypto. Using a *provider*
(GitHub/Gitea) as the identity gate remains forbidden; the IdP here is the homelab's SSO, the
same one a forward-auth proxy would delegate to.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from authlib.integrations.starlette_client import OAuth

if TYPE_CHECKING:
    from hangar.config import Settings

# The single registered OIDC client name (Authlib addresses clients by name, e.g. oauth.hangar).
CLIENT_NAME = "hangar"


def build_oauth(settings: Settings) -> OAuth:
    """Construct an Authlib ``OAuth`` registry with one registered OIDC client.

    Discovery (``server_metadata_url``), JWKS fetch/cache, PKCE, and full ID-token validation
    (signature, ``iss``/``aud``/``exp``/``nonce``) are all handled by Authlib on top of the
    already-present httpx.
    """
    client_kwargs: dict[str, Any] = {
        "scope": settings.oidc_scopes,
        "code_challenge_method": "S256",  # PKCE
    }
    # TLS trust for every IdP call Authlib makes (discovery / JWKS / token). Only override
    # httpx's `verify` when the operator opted in — a CA-bundle path for an internal CA, or
    # False for the insecure escape hatch. When unset this key is absent, so httpx keeps its
    # default certifi trust store and a public CA (Let's Encrypt via Traefik, …) verifies
    # exactly as before.
    verify = settings.oidc_tls_verify
    if verify is not None:
        client_kwargs["verify"] = verify

    oauth = OAuth()
    oauth.register(
        name=CLIENT_NAME,
        client_id=settings.oidc_client_id,
        client_secret=settings.oidc_client_secret,
        server_metadata_url=settings.discovery_url,
        client_kwargs=client_kwargs,
    )
    return oauth


_oauth: OAuth | None = None


def get_oauth(settings: Settings) -> OAuth:
    """Process-lifetime singleton OAuth registry (discovery/JWKS are cached within it)."""
    global _oauth
    if _oauth is None:
        _oauth = build_oauth(settings)
    return _oauth


def reset_oauth() -> None:
    """Drop the cached registry (used by tests that reconfigure OIDC settings)."""
    global _oauth
    _oauth = None


def resolve_identity(claims: Mapping[str, Any], settings: Settings) -> str:
    """The audit actor string from validated ID-token claims (username claim → ``sub``)."""
    return str(claims.get(settings.oidc_username_claim) or claims.get("sub") or "unknown")


def claim_groups(claims: Mapping[str, Any], settings: Settings) -> list[str]:
    """Lower-cased group names from the configured groups claim (list or single string)."""
    raw = claims.get(settings.oidc_groups_claim) or []
    if isinstance(raw, str):
        raw = [raw]
    return sorted({str(g).lower() for g in raw})


def _admits(ident: str, sub: str, groups: list[str], settings: Settings) -> bool:
    users = settings.oidc_allowed_users_list
    allowed_groups = settings.oidc_allowed_groups_list
    if not users and not allowed_groups:
        # Fail closed: the startup gate requires an allowlist in oidc mode (spec 003); an
        # empty one here must never mean "anyone the IdP authenticates".
        return False
    if users and (ident.lower() in users or (sub and sub.lower() in users)):
        return True
    return bool(allowed_groups and set(groups) & set(allowed_groups))


def is_admitted(claims: Mapping[str, Any], settings: Settings) -> bool:
    """Whether these claims pass the allowlist (user by email/sub, or an allowed group)."""
    return _admits(
        resolve_identity(claims, settings),
        str(claims.get("sub", "")),
        claim_groups(claims, settings),
        settings,
    )


def session_admitted(session: Mapping[str, Any], settings: Settings) -> bool:
    """Whether a session's stored identity still passes the CURRENT allowlist."""
    groups = session.get("groups") or []
    return _admits(
        str(session.get("actor") or ""),
        str(session.get("sub") or ""),
        [str(g) for g in groups] if isinstance(groups, list) else [],
        settings,
    )


def session_valid(session: Mapping[str, Any], settings: Settings, now: float) -> bool:
    """A session is valid only with an actor, an unexpired REQUIRED expiry, and an identity
    that still passes the current allowlist (spec 003 FR-009)."""
    if not session.get("actor"):
        return False
    exp = session.get("exp")
    try:
        if exp is None or now > float(exp):
            return False
    except (TypeError, ValueError):
        return False
    return session_admitted(session, settings)
