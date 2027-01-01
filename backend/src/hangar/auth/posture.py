"""Secret-free access posture (spec 003, FR-012/FR-013, contracts/access-posture.md).

One builder feeds three consumers: the startup warnings, ``GET /api/v1/access`` (which is
also the support/diagnostic export) and the SPA's evaluation banner and Add-connection
warnings. It reports *configuration state* — which mode, which restrictions are active or
ignored, key status, counts — and never the value of any secret.
"""

from __future__ import annotations

import ipaddress
from typing import TYPE_CHECKING, Any

from hangar.agent_contract import AgentAccessSource, AgentAuthMode
from hangar.config import AccessMode, Settings

if TYPE_CHECKING:
    from hangar.services.agent_access import AgentAccessState
    from hangar.services.service_token_scope import ServiceTokenScopeState

# Settings that restrict or configure a mode, keyed by the mode that enforces them. A
# setting configured while a *different* mode is active is ignored — and must be visible as
# such before the operator connects a provider (FR-013).
_MODE_SETTINGS: dict[AccessMode, tuple[str, ...]] = {
    AccessMode.forward_auth: (
        "forward_auth_allowed_user",
        "trusted_proxy_cidr",
        "trusted_proxy_secret",
    ),
    AccessMode.oidc: (
        "oidc_issuer",
        "oidc_client_id",
        "oidc_client_secret",
        "oidc_allowed_users",
        "oidc_allowed_groups",
        "session_secret",
    ),
}

_BROAD_V4 = 24
_BROAD_V6 = 64


def _env(field: str) -> str:
    return "HANGAR_" + field.upper()


def ignored_settings(settings: Settings) -> list[str]:
    """Configured settings that the active access mode does not enforce."""
    mode = settings.access_mode
    out: list[str] = []
    for owner, fields in _MODE_SETTINGS.items():
        if owner is mode:
            continue
        for field in fields:
            value = getattr(settings, field)
            if isinstance(value, str) and value.strip():
                out.append(_env(field))
    if settings.forward_auth is not None and settings.access_mode_select:
        # The legacy selector agreeing with the canonical one is redundant (and deprecated).
        out.append("HANGAR_FORWARD_AUTH")
    return out


def _broad_cidrs(settings: Settings) -> list[str]:
    broad = []
    for net in settings.trusted_proxy_networks:
        limit = _BROAD_V4 if isinstance(net, ipaddress.IPv4Network) else _BROAD_V6
        if net.prefixlen < limit:
            broad.append(str(net))
    return broad


def warnings_for(
    settings: Settings,
    credentials: dict[str, int] | None = None,
    agent: AgentAccessState | None = None,
    service_scope: ServiceTokenScopeState | None = None,
) -> list[dict[str, str]]:
    """Structured warnings ``{code, message}`` for the current configuration.

    ``agent`` is the agent channel's effective state (``services/agent_access.py``), which lives
    partly in the database; without it (the pre-migration startup gate) the agent warnings are
    left out here and logged by the lifespan once the state can be read."""
    from hangar.persistence.crypto import KeyStatus, classify_key

    mode = settings.access_mode
    out: list[dict[str, str]] = []

    def add(code: str, message: str) -> None:
        out.append({"code": code, "message": message})

    if mode is AccessMode.disabled:
        add(
            "evaluation-mode",
            "Access mode is 'disabled': there is NO access control. Every request is admitted "
            f"and audited as '{settings.operator}'. Use this only for a local evaluation on "
            "loopback; choose forward-auth or oidc before exposing Hangar to a network.",
        )
    if settings.access_mode_source == "HANGAR_FORWARD_AUTH" or (
        settings.forward_auth is not None and settings.access_mode_select
    ):
        add(
            "legacy-selector",
            "HANGAR_FORWARD_AUTH is deprecated; set HANGAR_ACCESS_MODE instead and remove it.",
        )
    if (settings.binds_public or not settings.binds_loopback) and settings.allow_public_bind:
        add(
            "public-bind",
            f"Bound to {settings.host} with HANGAR_ALLOW_PUBLIC_BIND=true: only the port "
            "publish, firewall or reverse proxy in front of Hangar limits who can reach it.",
        )
    for name in ignored_settings(settings):
        add(
            "ignored-setting",
            f"{name} is set but ignored in access mode "
            f"'{mode.value if mode else 'unset'}': it restricts nothing.",
        )
    if mode is AccessMode.forward_auth and not settings.trusted_proxy_secret:
        broad = _broad_cidrs(settings)
        if broad:
            add(
                "broad-proxy-cidr",
                f"HANGAR_TRUSTED_PROXY_CIDR ({', '.join(broad)}) is broader than /{_BROAD_V4} "
                f"(IPv4) or /{_BROAD_V6} (IPv6) and no HANGAR_TRUSTED_PROXY_SECRET is set. A "
                "Docker bridge gateway inside it lets any host process that reaches the "
                "published port forge the identity header. Set the proxy secret or narrow "
                "the CIDR to the proxy's network.",
            )
    if mode is AccessMode.oidc:
        if not settings.oidc_verify_ssl:
            add(
                "oidc-tls-disabled",
                "HANGAR_OIDC_VERIFY_SSL=false — identity-provider TLS verification is DISABLED "
                "(open to interception). Use HANGAR_OIDC_CA_BUNDLE for a private CA instead.",
            )
        if not settings.session_cookie_secure:
            add(
                "insecure-cookie",
                "HANGAR_SESSION_COOKIE_SECURE=false — the session cookie is sent over plain "
                "HTTP. Use this only for local http:// testing.",
            )
        if not settings.oidc_redirect_url:
            add(
                "derived-redirect",
                "HANGAR_OIDC_REDIRECT_URL is unset — the redirect URI is derived from request "
                "headers. Set it to the external https:// callback URL behind a proxy.",
            )
    if agent is not None:
        out.extend(agent_warnings(settings, agent, service_scope))
    key = classify_key(settings.secret_key)
    if key is KeyStatus.derived:
        add(
            "derived-key",
            "HANGAR_SECRET_KEY is not a generated Fernet key; it is folded into one. Rotate to "
            "a generated key (set the current value as HANGAR_SECRET_KEY_PREVIOUS).",
        )
    elif key is KeyStatus.missing:
        add(
            "no-encryption-key",
            "HANGAR_SECRET_KEY is not set: live provider credentials cannot be stored. Set it "
            "before connecting a provider.",
        )
    if settings.isolate_providers:
        add(
            "provider-isolation",
            "HANGAR_ISOLATE_PROVIDERS=true: live connections will not contact their providers "
            "and the background poller is stopped. This is a restore-drill instance; it "
            "cannot sync or remediate the real fleet.",
        )
    if credentials and credentials.get("unreadable"):
        add(
            "unreadable-credentials",
            f"{credentials['unreadable']} stored credential(s) cannot be decrypted with the "
            "configured key. Restore the key, set HANGAR_SECRET_KEY_PREVIOUS, or replace them.",
        )
    if credentials and credentials.get("rejected"):
        add(
            "rejected-credentials",
            f"{credentials['rejected']} connection(s) hold a credential the provider rejected "
            "(expired, revoked or uninstalled). They serve their last good snapshots until the "
            "credential is replaced or the connection reconnected on the Providers screen.",
        )
    return out


def agent_warnings(
    settings: Settings,
    agent: AgentAccessState,
    service_scope: ServiceTokenScopeState | None = None,
) -> list[dict[str, str]]:
    """The agent channel's warnings, when it is on (its state may come from Hangar or env).

    ``service_scope`` is the service token's stored scope (``services/service_token_scope.py``);
    without it the environment defaults are described (every connection, verify per
    HANGAR_AGENT_SERVICE_TOKEN_VERIFY)."""
    platform = settings.agent_auth is AgentAuthMode.platform
    # Shown whether the channel is on or off: it says who owns agent access on this install,
    # which matters before an operator switches the channel on.
    platform_info = (
        [
            {
                "code": "agent-auth-platform",
                "message": "HANGAR_AGENT_AUTH=platform: Hangar issues no agent tokens and honours "
                "none issued earlier (they are listed as suspended and can be revoked). "
                + "/mcp and /api/v1/agent/ answer only direct peers in "
                "HANGAR_AGENT_PLATFORM_PEERS"
                + (
                    " ('local': the networks this container is attached to, which includes any "
                    "other container on them, a reverse proxy among them)"
                    if settings.agent_platform_peers_local
                    else ""
                )
                + "; anyone else gets exactly what a path Hangar does not have gets, before any "
                "token is checked. So does a request carrying proxy-forwarding headers "
                "(X-Forwarded-For, Forwarded, Via and the like; best effort) "
                + (
                    "unless it comes from a platform peer that is not also in "
                    "HANGAR_FORWARDED_ALLOW_IPS or HANGAR_TRUSTED_PROXY_CIDR "
                    "(HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED=true)"
                    if settings.agent_platform_allow_forwarded
                    else "(a reverse proxy relaying outside traffic; "
                    "HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED is off)"
                )
                + (
                    ", and one whose Host header is not one of this container's own IP "
                    "addresses (a reverse proxy sends the public hostname; "
                    "HANGAR_AGENT_PLATFORM_HOST_CHECK=self)"
                    if settings.agent_platform_host_check
                    else " (the Host check is off: HANGAR_AGENT_PLATFORM_HOST_CHECK=off)"
                )
                + ". Agents connect through the platform, which also needs the service token. "
                + (
                    ""
                    if agent.enabled
                    else "Agent access is off, so the platform's service token is refused too "
                    "until it is switched on. "
                )
                + "Per-user throttling is the platform's job: Hangar sees every caller as the "
                "one service token (HANGAR_AGENT_PLATFORM_RATE_LIMIT requests per minute, "
                "HANGAR_AGENT_SERVICE_TOKEN_VERIFY_BUDGET verifications per 10 minutes, for all "
                "of them together). Set HANGAR_AGENT_AUTH=tokens and restart to issue agent "
                "tokens in Hangar again.",
            }
        ]
        if platform
        else []
    )
    if agent.source is AgentAccessSource.invalid:
        return platform_info + [
            {
                "code": "agent-access-invalid",
                "message": "The agent access choice stored in Hangar is unreadable, so /mcp and "
                "/api/v1/agent/ refuse every agent token (HANGAR_AGENT_ACCESS is not consulted). "
                "Switch agent access on or off on the Providers screen to store a valid choice.",
            }
        ]
    if not agent.enabled:
        return platform_info
    out: list[dict[str, str]] = []
    if agent.source is AgentAccessSource.hangar:
        origin = f"Agent access was turned on in Hangar by {agent.updated_by}"
        close = "turn it off on the Providers screen to close the channel"
    else:
        origin = "HANGAR_AGENT_ACCESS=true"
        close = (
            "unset the variable to close the channel"
            if agent.locked
            else "turn it off on the Providers screen (or unset the variable) to close the channel"
        )
    accepts = (
        "accept only the service token (HANGAR_AGENT_SERVICE_TOKEN); the authenticating platform "
        "in front of Hangar owns agent identity and access"
        if platform
        else "accept operator-issued agent tokens (scoped, expiring, revocable). Revoke unused "
        "tokens on the Providers screen"
    )
    out.append(
        {
            "code": "agent-access",
            "message": f"{origin}: /mcp and /api/v1/agent/ {accepts}; {close}."
            + (
                " The platform reaches /mcp and /api/v1/agent/ directly from "
                "HANGAR_AGENT_PLATFORM_PEERS, not through the reverse proxy, and must still pass "
                "the proxy trust (X-Hangar-Proxy-Secret, or an address in "
                "HANGAR_TRUSTED_PROXY_CIDR) and send no identity header other than the allowed "
                "operator's; the service token is the credential there (docs/agent-mcp.md)."
                if settings.access_mode is AccessMode.forward_auth and platform
                else " The proxy must route /mcp and /api/v1/agent/ to Hangar without SSO and "
                "must strip the identity header on those routes; the agent token is the "
                "credential there (docs/agent-mcp.md)."
                if settings.access_mode is AccessMode.forward_auth
                else ""
            ),
        }
    )
    out.extend(platform_info)
    if settings.agent_service_token is not None:
        verify = (
            service_scope.verify
            if service_scope is not None
            else settings.agent_service_token_verify
        )
        invalid = service_scope is not None and service_scope.source is AgentAccessSource.invalid
        follows_env = service_scope is None or service_scope.source is AgentAccessSource.environment
        if invalid:
            verify_origin = "its stored scope is unreadable"
        elif settings.agent_service_token_verify_locked:
            verify_origin = (
                "HANGAR_AGENT_SERVICE_TOKEN_VERIFY="
                f"{str(settings.agent_service_token_verify).lower()}, locked by "
                "HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED"
            )
        elif follows_env:
            verify_origin = (
                "HANGAR_AGENT_SERVICE_TOKEN_VERIFY=true"
                if verify
                else "HANGAR_AGENT_SERVICE_TOKEN_VERIFY is off"
            )
        else:
            verify_origin = "as scoped on the Providers screen"
        if invalid:
            reach = (
                "across NO connection: its scope stored in Hangar is unreadable, so it fails "
                "closed until an operator stores a scope again on the Providers screen"
            )
        elif service_scope is None or service_scope.all_connections:
            reach = "across every connection"
        else:
            n = len(service_scope.connection_ids or ())
            reach = f"across {n} chosen connection(s)"
        out.append(
            {
                "code": "agent-service-token",
                "message": "HANGAR_AGENT_SERVICE_TOKEN is set: /mcp and /api/v1/agent/ "
                + ("accept" if platform else "also accept")
                + f" that one service token, read-only (never fix:pr) {reach}, under the same "
                "rules as agent tokens. "
                + (
                    f"{verify_origin}: it may also request verifications, each a fresh provider "
                    "read that rewrites that repository's stored evaluation (bounded per service "
                    "token and per repository). "
                    if verify
                    else f"It cannot request verifications ({verify_origin}). "
                )
                + "Narrow what it reaches on the Providers screen. "
                + f"All of its callers share one budget of {settings.agent_platform_rate_limit} "
                "requests per minute (HANGAR_AGENT_PLATFORM_RATE_LIMIT). "
                + "It does not expire and cannot be revoked in Hangar: change or unset the "
                "variable and restart to rotate or remove it (docs/agent-mcp.md).",
            }
        )
    if settings.agent_fix_pr:
        out.append(
            {
                "code": "agent-fix-pr",
                "message": "HANGAR_AGENT_FIX_PR=true: agent tokens with the fix:pr scope can open "
                "fix pull requests (never a push, merge or settings change) for the repositories "
                "they name, bound to the change Hangar previewed. Unset it to refuse every agent "
                "write at once (docs/agent-mcp.md).",
            }
        )
    return out


def startup_warnings(settings: Settings) -> list[str]:
    return [w["message"] for w in warnings_for(settings)]


def build_posture(
    settings: Settings,
    credentials: dict[str, int],
    agent: AgentAccessState | None = None,
    service_scope: ServiceTokenScopeState | None = None,
) -> dict[str, Any]:
    """The access posture document (contracts/access-posture.md). Contains no secret."""
    from hangar.persistence.crypto import KeyStatus, classify_key

    mode = settings.access_mode
    key = classify_key(settings.secret_key)
    oidc: dict[str, Any] | None = None
    if mode is AccessMode.oidc:
        tls = (
            "disabled"
            if not settings.oidc_verify_ssl
            else ("ca-bundle" if settings.oidc_ca_bundle else "system")
        )
        oidc = {
            "issuer": settings.oidc_issuer,
            "redirect_url": settings.oidc_redirect_url or None,
            "tls": tls,
            "session_max_age_seconds": settings.session_max_age_seconds,
            "cookie_secure": settings.session_cookie_secure,
        }
    if mode is AccessMode.forward_auth:
        users = settings.forward_auth_allowed_users_list
        groups: list[str] = []
    elif mode is AccessMode.oidc:
        users = settings.oidc_allowed_users_list
        groups = settings.oidc_allowed_groups_list
    else:
        users, groups = [], []
    return {
        "mode": mode.value if mode else "disabled",
        "selector": settings.access_mode_source,
        "evaluation": mode is AccessMode.disabled,
        "bind": {
            "host": settings.host,
            "public": settings.binds_public,
            "public_bind_allowed": settings.allow_public_bind,
        },
        "identity": {
            "allowed_users": users,
            "allowed_groups": groups,
            "user_header": (
                settings.forward_auth_user_header if mode is AccessMode.forward_auth else None
            ),
        },
        "proxy_trust": {
            "cidrs": [str(n) for n in settings.trusted_proxy_networks],
            "secret_configured": bool(settings.trusted_proxy_secret),
        },
        "oidc": oidc,
        "encryption": {
            "status": key.value,
            "previous_configured": bool(settings.secret_key_previous),
            "can_store": key in {KeyStatus.fernet, KeyStatus.derived},
        },
        "credentials": credentials,
        "ignored": ignored_settings(settings),
        "warnings": warnings_for(settings, credentials, agent, service_scope),
    }
