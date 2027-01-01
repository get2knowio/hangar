"""Environment/secret-driven settings and startup validation (FR-027–FR-032).

All operational configuration is supplied via ``HANGAR_*`` environment variables
or secret mounts — there is no in-app configuration UI (Constitution V). The access
mode is *fail-closed*: an access mode MUST be chosen explicitly or the app refuses to
start (FR-029, enforced in :func:`validate_startup`). The canonical selector is
``HANGAR_ACCESS_MODE`` (``forward-auth`` | ``oidc`` | ``disabled``); when unset, the
legacy ``HANGAR_FORWARD_AUTH`` (``enabled`` | ``disabled``) is honored for backward
compatibility.
"""

from __future__ import annotations

import hmac
import ipaddress
import re
from enum import StrEnum
from pathlib import Path
from urllib.parse import quote

from pydantic import Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from hangar import netif
from hangar.agent_contract import AgentAuthMode
from hangar.netif import is_internal, wildcard_bind_addresses


class AccessMode(StrEnum):
    forward_auth = "forward-auth"
    oidc = "oidc"
    disabled = "disabled"


class StartupError(RuntimeError):
    """Raised when configuration is unsafe to run (fail-closed, FR-029/FR-030)."""


class Settings(BaseSettings):
    """Typed view over the ``HANGAR_*`` environment.

    Parsing here is permissive (a value may be missing); *enforcement* of the
    non-negotiable security invariants happens in :func:`validate_startup` so that
    the failure is a single, explicit, well-messaged gate (Constitution III).
    """

    model_config = SettingsConfigDict(
        env_prefix="HANGAR_", env_file=".env", extra="ignore", populate_by_name=True
    )

    # --- access mode (FR-027–FR-031) ---
    # Canonical selector: forward-auth | oidc | disabled. Optional at parse time;
    # required-and-validated at startup (fail-closed). When unset, the legacy
    # HANGAR_FORWARD_AUTH var below is consulted for backward compatibility.
    access_mode_select: str | None = Field(default=None, alias="HANGAR_ACCESS_MODE")

    # --- forward-auth (legacy gate; still fully supported) ---
    # Optional at parse time; required-and-validated at startup (fail-closed).
    forward_auth: str | None = Field(default=None, description="enabled|disabled — legacy selector")
    forward_auth_user_header: str = Field(default="Remote-User")
    forward_auth_allowed_user: str | None = Field(default=None)
    trusted_proxy_cidr: str | None = Field(default=None)
    trusted_proxy_secret: str | None = Field(default=None)
    allow_public_bind: bool = Field(default=False)
    operator: str = Field(default="local-operator", description="audit actor in disabled mode")

    # --- OIDC (app-native login; HANGAR_OIDC_*) ---
    oidc_issuer: str | None = Field(default=None, description="OIDC issuer base URL (discovery)")
    oidc_client_id: str | None = Field(default=None)
    oidc_client_secret: str | None = Field(default=None)
    # Explicit redirect URI (recommended behind a proxy); else derived from the request.
    oidc_redirect_url: str | None = Field(default=None)
    oidc_scopes: str = Field(default="openid email profile")
    oidc_username_claim: str = Field(default="email", description="claim used as the audit actor")
    # Optional allowlist — admit any authenticated user when both are empty.
    oidc_allowed_users: str | None = Field(default=None, description="CSV of allowed emails/subs")
    oidc_allowed_groups: str | None = Field(default=None, description="CSV of allowed groups")
    oidc_groups_claim: str = Field(default="groups")
    oidc_post_logout_redirect_url: str | None = Field(default=None)
    # TLS trust for the IdP calls (discovery / JWKS / token). Both default to "use the
    # system/certifi trust store" — so a public CA (e.g. Let's Encrypt via Traefik) verifies
    # unchanged. Set a CA bundle for an internal CA; the verify=false escape hatch is for
    # local/homelab self-signed setups only and warns loudly at startup.
    oidc_ca_bundle: str | None = Field(
        default=None, description="path to a PEM CA bundle to trust for OIDC IdP TLS"
    )
    oidc_verify_ssl: bool = Field(
        default=True, description="set false to disable OIDC IdP TLS verification (insecure)"
    )

    # --- session cookie (OIDC mode) ---
    # Dedicated cookie-signing key. Required (>=32 chars, distinct from HANGAR_SECRET_KEY) in
    # oidc mode; there is deliberately NO fallback to the credential-encryption key, so
    # rotating one never silently rotates the other.
    session_secret: str | None = Field(default=None, description="OIDC session signing key")
    session_cookie_name: str = Field(default="hangar_session")
    session_max_age_seconds: int = Field(default=28800)  # 8h
    session_cookie_secure: bool = Field(
        default=True, description="set false only for local http dev"
    )

    # --- crypto (FR-032) ---
    secret_key: str | None = Field(default=None, description="Fernet key for credential encryption")
    # Decrypt-only previous key, set while rotating HANGAR_SECRET_KEY. At startup every stored
    # secret readable with it is re-encrypted under the current key (persistence/rotation.py).
    secret_key_previous: str | None = Field(
        default=None, description="previous HANGAR_SECRET_KEY, decrypt-only (key rotation)"
    )

    # --- GitHub App "Connect with GitHub" flow (#25) ---
    # The instance's browser-visible base URL (e.g. https://hangar.lan), used to build the
    # GitHub App manifest's redirect/setup callback URLs. LAN/VPN URLs are valid — the
    # callbacks are browser redirects, GitHub never connects inbound. When unset it is derived
    # from the incoming request (mirrors HANGAR_OIDC_REDIRECT_URL).
    base_url: str | None = Field(
        default=None, description="instance browser base URL for GitHub App callbacks"
    )
    # A GitHub App created from Hangar's manifest is **private** by default (installable only
    # on the account that owns it — the operator's personal account). Set this true to register
    # it **public** so it can also be installed on the operator's organizations (one Hangar
    # connection per org). "Public" only means installable beyond the owner account — it does
    # NOT list the App on the Marketplace, and Hangar still solely holds the App's private key.
    # Affects newly provisioned Apps only; an existing App is flipped in its GitHub settings.
    github_app_public: bool = Field(
        default=False, description="register the GitHub App as public (installable on orgs)"
    )

    # --- agent access (spec 008) ---
    # Opt-in MCP agent channel. Off by default: while off every /mcp and /api/v1/agent/
    # request is refused and no agent token can be issued. Turning it on opens only the exact
    # MCP endpoint /mcp (spec 016) and the /api/v1/agent/ prefix, and only to operator-issued,
    # scoped, expiring, revocable tokens that still pass this instance's access mode
    # (forward-auth keeps its trusted-proxy requirement). It weakens no existing gate. See
    # docs/agent-mcp.md.
    #
    # This is the install's DEFAULT: an operator admitted to Hangar can switch the channel on
    # or off on the Providers screen, and that stored choice then wins over this variable
    # (services/agent_access.py), read on every agent request.
    agent_access: bool = Field(
        default=False,
        description="default for the opt-in MCP agent channel (/mcp and /api/v1/agent/) "
        "until it is switched in Hangar",
    )
    # Host-operator lock. When true, HANGAR_AGENT_ACCESS is final: a choice stored in Hangar is
    # ignored and the switch on the Providers screen is refused. Set it with
    # HANGAR_AGENT_ACCESS=false to forbid the agent channel on this host. It can only take
    # control away from the UI, never open anything. See docs/configuration.md.
    agent_access_locked: bool = Field(
        default=False,
        description="make HANGAR_AGENT_ACCESS final; refuse switching agent access in Hangar",
    )
    # Spec 012: agent fix PRs (``hangar_open_fix_pr``). Off by default. When false no
    # ``fix:pr`` token can be issued, no plan id is issued, and every fix-PR call is refused —
    # checked on every request, so turning it off stops existing tokens at once. It only adds
    # a capability on top of HANGAR_AGENT_ACCESS; it relaxes no gate. See docs/agent-mcp.md.
    agent_fix_pr: bool = Field(
        default=False, description="allow fix:pr agent tokens to open fix pull requests"
    )
    # Durable limits on agent PR attempts (a plain bound; lower is stricter). Per token per
    # rolling 24 h, and per (connection, repo) per rolling hour across all agent tokens.
    agent_fix_pr_per_token_daily: int = Field(
        default=10, ge=1, le=100, description="agent fix-PR attempts per token per 24 h"
    )
    agent_fix_pr_per_repo_hourly: int = Field(
        default=3, ge=1, le=20, description="agent fix-PR attempts per repository per hour"
    )
    # One long-lived, read-only bearer secret for an MCP front end or other trusted service
    # that fronts Hangar's agent channel. Accepted exactly where agent tokens are (/mcp and
    # /api/v1/agent/, same middleware branch, same forward-auth proxy rules) and only while the
    # agent channel is on; it holds the read scopes only (never fix:pr) across every
    # connection. Unset (or empty) = not accepted. Rotate by changing it and restarting. The
    # startup gate refuses a short value or one equal to another Hangar secret. See
    # docs/agent-mcp.md ("Service token for an MCP front end").
    agent_service_token: str | None = Field(
        default=None,
        description="read-only service token accepted on /mcp and /api/v1/agent/",
    )
    # Whether the service token may also call hangar_verify_fix (the ``verify`` scope). Off by
    # default: a verification is a fresh provider read of one repository whose result is
    # written as that repository's stored evaluation, and the service token reaches every
    # connection, so one front end could otherwise drive provider reads across the whole fleet.
    # Even when on, service-token verifications have their own budget on top of the per-repo
    # bounds (services/verification.py). Without the service token set this changes nothing.
    agent_service_token_verify: bool = Field(
        default=False,
        description="let HANGAR_AGENT_SERVICE_TOKEN also request verifications (provider reads)",
    )
    # Host-operator lock for the line above, like HANGAR_AGENT_ACCESS_LOCKED: when true,
    # HANGAR_AGENT_SERVICE_TOKEN_VERIFY is final — a verify choice stored in Hangar is ignored and
    # changing it in Hangar is refused. It only takes control away from the UI.
    agent_service_token_verify_locked: bool = Field(
        default=False,
        description="make HANGAR_AGENT_SERVICE_TOKEN_VERIFY final; refuse changing it in Hangar",
    )
    # The service token's own request budget (requests per minute), in both agent auth modes.
    # Behind an authenticating platform every agent arrives as this one principal, so the
    # per-token budget of an issued token (120/min) would be shared by the whole fleet; per-user
    # throttling is the platform's job, and this bounds the platform as a whole.
    agent_platform_rate_limit: int = Field(
        default=600,
        ge=1,
        le=10000,
        description="requests per minute for HANGAR_AGENT_SERVICE_TOKEN (all of its callers)",
    )
    # The service token's verification budget per 10 minutes, across every repository, on top of
    # the per-repository bounds (services/verification.py).
    agent_service_token_verify_budget: int = Field(
        default=10,
        ge=1,
        le=200,
        description="verifications per 10 minutes for HANGAR_AGENT_SERVICE_TOKEN",
    )

    # Who owns agent identity and access: ``tokens`` (Hangar issues agent tokens; the default)
    # or ``platform`` (an authenticating platform in front of Hangar does: no token is issued or
    # honoured, only HANGAR_AGENT_SERVICE_TOKEN, which is then required). Read as a raw string
    # and judged by validate_startup (G27), so an unrecognised value refuses startup with a
    # message naming the variable; until then it is treated as ``platform`` (the narrower).
    agent_auth_select: str | None = Field(default=None, alias="HANGAR_AGENT_AUTH")
    # Platform mode only: the direct peers (comma-separated IP addresses / CIDR networks; no
    # "*"; "local" = the networks of the container's own non-loopback interfaces) that /mcp and
    # /api/v1/agent/ answer at all. Every other peer gets exactly what a path Hangar does not
    # have gets, before any token, switch or throttle is consulted (auth/platform_peers.py).
    # REQUIRED in platform mode, format checked in any mode (G28). Ignored in tokens mode.
    agent_platform_peers: str | None = Field(
        default=None,
        description="platform mode: the only direct peers /mcp and /api/v1/agent/ answer",
    )
    # Platform mode only: whether a request from a platform peer may carry proxy-forwarding
    # headers (X-Forwarded-For, X-Forwarded-Host, Forwarded, X-Real-IP). Off: any of them gets
    # the 404 (a relay of outside traffic). On, for a platform that adds them itself — but never
    # from a peer that is also in HANGAR_FORWARDED_ALLOW_IPS or HANGAR_TRUSTED_PROXY_CIDR (the
    # reverse proxy relaying public traffic).
    agent_platform_allow_forwarded: bool = Field(
        default=False,
        description="platform mode: let platform peers send proxy-forwarding headers",
    )
    # Platform mode only: ``self`` (the default) — an agent-path request's Host header must be
    # an IP literal (optionally with a port) equal to one of the container's own addresses, as
    # a platform addressing the container directly sends; a reverse proxy relaying public
    # traffic sends the public hostname instead. ``off`` skips the check. Read as a raw string
    # and judged by G28; until then an unrecognised value is treated as ``self`` (the narrower).
    agent_platform_host_check_select: str | None = Field(
        default=None, alias="HANGAR_AGENT_PLATFORM_HOST_CHECK"
    )

    # --- webhooks (FR-033) ---
    webhook_secret: str | None = Field(
        default=None,
        description="HMAC secret for inbound provider webhooks; required to accept them",
    )

    # --- persistence ---
    # SQLite is the default. The full URL escape hatch is HANGAR_DATABASE_URL; the
    # discrete HANGAR_POSTGRES_* vars below are the ergonomic way to point Hangar at a
    # Postgres instance (and take precedence — see effective_database_url).
    database_url: str = Field(default="sqlite+aiosqlite:///./hangar.db")

    # --- postgres (discrete; optional) ---
    # Setting HANGAR_POSTGRES_HOST switches Hangar to Postgres; the URL is assembled from
    # these. Password has no default (it is a secret); the rest default for the bundled
    # compose `postgres` service so a minimal config is just HOST + PASSWORD.
    postgres_host: str | None = Field(default=None, description="set to enable Postgres")
    postgres_port: int = Field(default=5432)
    postgres_db: str = Field(default="hangar")
    postgres_user: str = Field(default="hangar")
    postgres_password: str | None = Field(default=None, description="required when host is set")
    postgres_sslmode: str | None = Field(
        default=None,
        description="libpq sslmode (require/verify-full/…); forwarded to asyncpg's ssl arg",
    )

    # --- networking / runtime ---
    host: str = Field(default="127.0.0.1")
    port: int = Field(default=8000)
    # Which direct peers may set X-Forwarded-For / X-Forwarded-Proto (uvicorn's
    # forwarded_allow_ips: comma-separated IPs/CIDRs, or "*"). Only the client address used for
    # throttling/logging and the request scheme follow it; trust decisions never do
    # (hangar.auth.client_address). Format checked at startup (G26).
    forwarded_allow_ips: str = Field(default="127.0.0.1")

    # --- sync / poller (Constitution VI) ---
    poll_interval_seconds: int = Field(default=300)
    stale_after_seconds: int = Field(default=900)
    # Spec 006: beyond-500 policy. Discovery pages through a connection's listing up to
    # `discovery_max_repos` (reaching it marks the listing partial, so nothing is pruned);
    # each cycle interrogates at most `sync_repos_per_cycle` repos, least recently attempted
    # first, so every listed repo is attempted within ceil(N / budget) cycles. Plain knobs.
    # 100 covers a typical single-operator fleet in one steady-state cycle; larger fleets
    # raise it, and on GitHub the provider-reported quota (`sync_quota_share`) bounds a cycle
    # before this cap does anyway.
    sync_repos_per_cycle: int = Field(
        default=100, ge=1, description="max repos interrogated per connection per poll cycle"
    )
    discovery_max_repos: int = Field(
        default=5000, ge=1, description="max repos discovered per connection (listing cap)"
    )
    # Issue #226: the share of a connection's provider-reported hourly request quota the poller
    # may spend. Each cycle may spend `limit x share x poll_interval / 3600` quota-consuming
    # requests, and stops interrogating while the provider reports `remaining` at or below
    # `limit x (1 - share)` — the rest is left for operator actions, agent verification and
    # other tools sharing the credential. Only a provider that reports its quota (GitHub's
    # X-RateLimit-* headers) is bounded this way; otherwise the repo budget above applies.
    sync_quota_share: float = Field(
        default=0.8,
        gt=0,
        le=1,
        description="share of the provider's hourly request quota the poller may spend",
    )
    # Provider-client resilience: a hung request must not stall the whole poll cycle, and a
    # single repo's interrogation fans out many sub-requests — bound the burst so it doesn't
    # trip GitHub's secondary (concurrency) rate limits. Both are plain knobs, not security
    # gates. Rate-limit/5xx retries (honoring Retry-After) are handled inside the adapter.
    github_http_timeout_seconds: float = Field(default=30.0, description="per-request HTTP timeout")
    github_max_concurrency: int = Field(
        default=8, description="max concurrent provider sub-requests per repo interrogation"
    )
    # --- bulk remediation (spec 011) ---
    # The fallback switch the prompt asks for: false keeps bulk PLANNING (read-only previews)
    # and refuses every bulk write (confirm/resume/retry → 409). It only restricts; single-repo
    # remediation is unaffected.
    # Off by default for the beta: bulk runs are proven only against fakes until the
    # real-provider mixed batch (#235) is recorded. Planning stays available either way.
    bulk_writes: bool = Field(
        default=False, description="allow confirming bulk remediation runs (false: plan only)"
    )
    # How many connections a bulk run works on at once. Targets of one connection always run
    # one at a time (GitHub asks for serial requests per credential); a plain bound, not a gate.
    bulk_concurrency: int = Field(
        default=2, ge=1, le=8, description="connections a bulk run works on in parallel"
    )
    # Off by default — production runs against real provider connections only. Set true
    # (or use the test/offline harness) to load the prototype sample fixtures.
    seed_demo_data: bool = Field(default=False, description="load sample fixtures on first boot")

    # --- restore drill (spec 007) ---
    # true = this instance must never reach a provider: every live connection refuses at the
    # provider seam, the provider-reaching routes outside it answer 409, and the background
    # poller does not start. It only restricts; it relaxes no security gate. Empty = unset.
    isolate_providers: bool = Field(
        default=False, description="restore drill: refuse every provider call for live connections"
    )

    # --- static SPA (production single-stack) ---
    static_dir: str | None = Field(default=None, description="built SPA dir to serve at /")

    @field_validator("forward_auth")
    @classmethod
    def _normalize_mode(cls, v: str | None) -> str | None:
        # Compose forwards an unset variable as an empty string: empty means "not set".
        if v is None or not v.strip():
            return None
        v = v.strip().lower()
        if v in {"forward-auth", "forward_auth"}:
            return "enabled"
        return v

    @field_validator("agent_service_token", mode="before")
    @classmethod
    def _unset_service_token(cls, v: object) -> object:
        # Compose forwards an unset variable as an empty string: empty means "not set". Any
        # other value (whitespace included) is kept as given and judged by validate_startup.
        return None if v == "" else v

    @field_validator("agent_platform_peers", mode="before")
    @classmethod
    def _unset_platform_peers(cls, v: object) -> object:
        # Compose forwards an unset variable as an empty string: empty means "not set". Any
        # other value is kept as given and judged by validate_startup (G28).
        return None if v == "" else v

    @field_validator("agent_platform_host_check_select", mode="before")
    @classmethod
    def _normalize_host_check(cls, v: object) -> object:
        # Compose forwards an unset variable as an empty string: empty means "not set".
        if v is None:
            return None
        text = str(v).strip().lower()
        return text or None

    @field_validator("agent_auth_select", mode="before")
    @classmethod
    def _normalize_agent_auth(cls, v: object) -> object:
        # Compose forwards an unset variable as an empty string: empty means "not set".
        if v is None:
            return None
        text = str(v).strip().lower()
        return text or None

    @field_validator("isolate_providers", mode="before")
    @classmethod
    def _strict_isolation(cls, v: object) -> bool:
        # Strict on purpose (spec 007 FR-013): a value we cannot read must refuse startup, never
        # silently run a restore drill that may contact production providers.
        if v is None or isinstance(v, bool):
            return bool(v)
        text = str(v).strip().lower()
        if text in {"", "false", "0", "no", "off"}:
            return False
        if text in {"true", "1", "yes", "on"}:
            return True
        raise ValueError(
            "HANGAR_ISOLATE_PROVIDERS must be true or false; refusing to start rather than "
            "guess whether this instance may contact providers"
        )

    @field_validator("access_mode_select")
    @classmethod
    def _normalize_access_mode(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        v = v.strip().lower().replace("_", "-")
        if v not in {m.value for m in AccessMode}:
            raise ValueError(
                f"HANGAR_ACCESS_MODE must be one of {[m.value for m in AccessMode]}, got '{v}'"
            )
        return v

    @field_validator("trusted_proxy_cidr")
    @classmethod
    def _validate_cidr(cls, v: str | None, info: ValidationInfo) -> str | None:
        if v:
            for part in v.split(","):
                ipaddress.ip_network(part.strip(), strict=False)
        return v

    @property
    def legacy_access_mode(self) -> AccessMode | None:
        """The mode the legacy HANGAR_FORWARD_AUTH selector names, if it names a valid one."""
        if self.forward_auth == "enabled":
            return AccessMode.forward_auth
        if self.forward_auth == "disabled":
            return AccessMode.disabled
        return None

    @property
    def access_mode_source(self) -> str | None:
        """Which selector decided the mode: the canonical or the legacy variable name."""
        if self.access_mode_select:
            return "HANGAR_ACCESS_MODE"
        if self.legacy_access_mode is not None:
            return "HANGAR_FORWARD_AUTH"
        return None

    @property
    def access_mode(self) -> AccessMode | None:
        # Precedence: the canonical HANGAR_ACCESS_MODE wins; the legacy HANGAR_FORWARD_AUTH
        # (enabled|disabled) is consulted only when the canonical selector is unset/empty.
        # A disagreement between the two is refused by validate_startup (ambiguous).
        if self.access_mode_select:
            return AccessMode(self.access_mode_select)
        return self.legacy_access_mode  # None ⇒ fail-closed: nothing chosen

    @property
    def agent_auth_valid(self) -> bool:
        """Whether ``HANGAR_AGENT_AUTH`` is unset or names a mode (G27 refuses otherwise)."""
        return self.agent_auth_select is None or self.agent_auth_select in {
            m.value for m in AgentAuthMode
        }

    @property
    def agent_auth(self) -> AgentAuthMode:
        """The agent auth mode. Unset means ``tokens``; an unrecognised value — refused at
        startup — is read as ``platform``, the mode that honours fewer credentials."""
        if self.agent_auth_select is None:
            return AgentAuthMode.tokens
        if self.agent_auth_select == AgentAuthMode.tokens.value:
            return AgentAuthMode.tokens
        return AgentAuthMode.platform

    @property
    def agent_platform_peer_networks(self) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        """The networks ``HANGAR_AGENT_PLATFORM_PEERS`` names (empty when unset or unusable).

        ``local`` contributes the networks of the container's own interfaces, read once per
        process (:func:`hangar.netif.local_interfaces`); unreadable, it contributes nothing.
        A list covering every address (refused by G28) matches nothing here either.
        """
        from hangar.auth.client_address import (
            covers_every_address,
            parse_address_list,
            split_local,
        )

        if self.agent_platform_peers is None:
            return []
        has_local, others = split_local(self.agent_platform_peers)
        nets = parse_address_list(",".join(others)) if others else []
        if has_local:
            local = netif.local_interfaces()
            nets.extend(local.networks if local else ())
        return [] if covers_every_address(nets) else nets

    def agent_platform_peer_admitted(self, peer: str | None) -> bool:
        """Whether the direct ``peer`` is one ``HANGAR_AGENT_PLATFORM_PEERS`` names.

        An explicitly listed address or network admits it as listed. ``local`` admits a peer
        on one of the container's own networks **unless it is one of their gateways**
        (:meth:`hangar.netif.LocalInterfaces.admits`): on a Docker bridge the gateway is the
        host, and a published port's forwarder connects from it on behalf of any local
        process. A list covering every address (refused by G28) admits nothing.
        """
        from hangar.auth.client_address import address_in, parse_address_list, split_local

        if self.agent_platform_peers is None or not peer:
            return False
        if not self.agent_platform_peer_networks:
            return False  # unusable, or covering every address
        has_local, others = split_local(self.agent_platform_peers)
        if others and address_in(peer, parse_address_list(",".join(others))):
            return True
        local = netif.local_interfaces() if has_local else None
        if local is None:
            return False
        try:
            ip = ipaddress.ip_address(peer)
        except ValueError:
            return False
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped  # a dual-stack socket's IPv4 peer
        return local.admits(ip)

    @property
    def agent_platform_peers_local(self) -> bool:
        """Whether ``HANGAR_AGENT_PLATFORM_PEERS`` names ``local``."""
        from hangar.auth.client_address import split_local

        return self.agent_platform_peers is not None and split_local(self.agent_platform_peers)[0]

    @property
    def agent_platform_host_check_valid(self) -> bool:
        """Whether ``HANGAR_AGENT_PLATFORM_HOST_CHECK`` is unset, ``self`` or ``off`` (G28)."""
        return self.agent_platform_host_check_select in {None, "self", "off"}

    @property
    def agent_platform_host_check(self) -> bool:
        """Whether platform mode requires Host to be one of the container's own addresses.

        Unset means ``self`` (on); only an explicit ``off`` turns it off — an unrecognised
        value, refused at startup, reads as on, the narrower answer."""
        return self.agent_platform_host_check_select != "off"

    @property
    def oidc_allowed_users_list(self) -> list[str]:
        if not self.oidc_allowed_users:
            return []
        return [u.strip().lower() for u in self.oidc_allowed_users.split(",") if u.strip()]

    @property
    def oidc_allowed_groups_list(self) -> list[str]:
        if not self.oidc_allowed_groups:
            return []
        return [g.strip().lower() for g in self.oidc_allowed_groups.split(",") if g.strip()]

    @property
    def effective_session_secret(self) -> str | None:
        """Cookie-signing key for OIDC sessions — the dedicated secret only (no fallback)."""
        return self.session_secret or None

    @property
    def forward_auth_allowed_users_list(self) -> list[str]:
        if not self.forward_auth_allowed_user or not self.forward_auth_allowed_user.strip():
            return []
        return [self.forward_auth_allowed_user.strip()]

    @property
    def use_postgres(self) -> bool:
        """True when discrete Postgres vars select Postgres over the SQLite/URL default."""
        return bool(self.postgres_host)

    @property
    def effective_database_url(self) -> str:
        """The DB URL the app and Alembic actually use.

        Discrete HANGAR_POSTGRES_* vars win (they are how a Docker deployment opts into
        Postgres, overriding the image's SQLite HANGAR_DATABASE_URL default); otherwise the
        ``database_url`` field (explicit override, else the SQLite default) is returned.
        """
        if not self.use_postgres:
            return self.database_url
        # quote(safe="") so a password/user with @ : / # is URL-safe in the netloc.
        user = quote(self.postgres_user, safe="")
        password = quote(self.postgres_password or "", safe="")
        url = (
            f"postgresql+asyncpg://{user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )
        # asyncpg's `ssl` arg accepts the libpq sslmode names directly
        # (disable/allow/prefer/require/verify-ca/verify-full); forward the mode
        # verbatim so 'verify-full' actually verifies instead of degrading to bare
        # encryption. SQLAlchemy passes ?ssl=<v> straight through to asyncpg, which
        # rejects an unknown value (a hardcoded 'true' would fail at connect time).
        if self.postgres_sslmode:
            url += f"?ssl={quote(self.postgres_sslmode.strip().lower(), safe='')}"
        return url

    @property
    def discovery_url(self) -> str | None:
        if not self.oidc_issuer:
            return None
        return f"{self.oidc_issuer.rstrip('/')}/.well-known/openid-configuration"

    @property
    def oidc_tls_verify(self) -> bool | str | None:
        """httpx ``verify`` override for the IdP TLS calls, or ``None`` to keep the default.

        ``None`` means "don't override" — Authlib/httpx use their default certifi trust store,
        so a public CA (Let's Encrypt via Traefik, etc.) verifies exactly as before. Returns a
        CA-bundle path for an internal CA, or ``False`` for the insecure escape hatch.
        """
        if not self.oidc_verify_ssl:
            return False
        if self.oidc_ca_bundle:
            return self.oidc_ca_bundle
        return None

    @property
    def trusted_proxy_networks(self) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        if not self.trusted_proxy_cidr:
            return []
        return [
            ipaddress.ip_network(p.strip(), strict=False)
            for p in self.trusted_proxy_cidr.split(",")
        ]

    @property
    def binds_loopback(self) -> bool:
        """True if the configured bind host is a loopback address or ``localhost``."""
        try:
            return ipaddress.ip_address(self.host).is_loopback
        except ValueError:
            return self.host in {"localhost", "localhost.localdomain"}

    @property
    def binds_public(self) -> bool:
        """True if the configured bind host is not loopback/internal."""
        try:
            ip = ipaddress.ip_address(self.host)
        except ValueError:
            # A hostname (not a literal IP). Conservatively treat non-localhost names as
            # public so the FR-030 gate fails closed.
            return self.host not in {"localhost", "localhost.localdomain"}
        # 0.0.0.0 / :: bind to *every* interface of the network namespace, so the bind is
        # public exactly when one of those interfaces is (Constitution III). In a container
        # on a bridge network they are loopback plus a private address; on a host with a
        # public address, or when they cannot be read, the bind counts as public.
        # (``is_private`` on the unspecified address itself varies by Python version.)
        if ip.is_unspecified:
            addresses = wildcard_bind_addresses(ip)
            return addresses is None or not all(is_internal(a) for a in addresses)
        return not is_internal(ip)


# Minimum length for operator-supplied shared secrets (proxy secret, session secret, a
# non-Fernet encryption secret). 32 characters of a generated value is >=128 bits.
MIN_SECRET_LENGTH = 32

_ALL_ADDRESSES = {ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("::/0")}


def _refuse(problems: list[str]) -> None:
    if problems:
        raise StartupError("Hangar refuses to start (fail-closed):\n  - " + "\n  - ".join(problems))


# The other secrets the agent service token must not reuse: reusing one would make a leak of
# either a leak of both (and, for the proxy secret, would let the token holder pose as the proxy).
_DISTINCT_FROM_SERVICE_TOKEN = (
    ("HANGAR_SECRET_KEY", "secret_key"),
    ("HANGAR_SECRET_KEY_PREVIOUS", "secret_key_previous"),
    ("HANGAR_SESSION_SECRET", "session_secret"),
    ("HANGAR_TRUSTED_PROXY_SECRET", "trusted_proxy_secret"),
    ("HANGAR_OIDC_CLIENT_SECRET", "oidc_client_secret"),
    ("HANGAR_WEBHOOK_SECRET", "webhook_secret"),
    ("HANGAR_POSTGRES_PASSWORD", "postgres_password"),
)


# The issued agent token's shape (``auth/agent_tokens.py``: ``TOKEN_PREFIX`` and ``_TOKEN_RE``),
# repeated here because that module imports this one; a unit test asserts they stay equal.
_ISSUED_TOKEN_PREFIX = "hgr_"
_ISSUED_TOKEN_RE = re.compile(r"^hgr_(at_[0-9a-f]{12})_([A-Za-z0-9_-]{43})$")
# A floor on distinct characters, not an entropy estimate: it refuses the values a person
# types or pastes by mistake ("a" * 32, "abcd" * 8, "password" * 4 has 7) while every
# generated value passes with a vast margin — `openssl rand -hex 32` (64 hex characters) and
# `secrets.token_urlsafe(32)` (43 of 64 symbols) virtually always show 15+ distinct
# characters. Real entropy cannot be measured from one sample; this catches the obvious cases.
MIN_SERVICE_TOKEN_DISTINCT_CHARS = 10


def service_token_problems(settings: Settings) -> list[str]:
    """Why ``HANGAR_AGENT_SERVICE_TOKEN`` is unsafe to accept (G25); empty when unset or fine.

    The messages name variables only — never the value.
    """
    token = settings.agent_service_token
    if token is None:
        return []
    problems: list[str] = []
    if len(token) < MIN_SECRET_LENGTH:
        problems.append(
            f"HANGAR_AGENT_SERVICE_TOKEN must be at least {MIN_SECRET_LENGTH} characters. "
            "Generate one with python -c 'import secrets; print(secrets.token_urlsafe(32))'."
        )
    if token.startswith(_ISSUED_TOKEN_PREFIX) or _ISSUED_TOKEN_RE.match(token):
        # An issued agent token pasted here would outlive its own revocation and expiry (the
        # service token is tried first and is never revoked in Hangar) and would gain every
        # connection. The two kinds of credential must never share a shape.
        problems.append(
            f"HANGAR_AGENT_SERVICE_TOKEN must not be an issued agent token or start with "
            f"'{_ISSUED_TOKEN_PREFIX}' (the issued-token prefix). Generate a new random value "
            "instead, e.g. openssl rand -hex 32."
        )
    elif len(set(token)) < MIN_SERVICE_TOKEN_DISTINCT_CHARS:
        problems.append(
            f"HANGAR_AGENT_SERVICE_TOKEN must contain at least {MIN_SERVICE_TOKEN_DISTINCT_CHARS} "
            "different characters: a repeated or patterned value is guessable whatever its "
            "length. Generate a new random value, e.g. openssl rand -hex 32."
        )
    if not all("!" <= ch <= "~" for ch in token):
        # It travels as `Authorization: Bearer <token>`, and the bearer value is trimmed: a
        # space, control or non-ASCII character could never match (or could not be sent).
        problems.append(
            "HANGAR_AGENT_SERVICE_TOKEN may contain only printable ASCII characters without "
            "spaces (it is sent as an HTTP bearer token)."
        )
    for name, attr in _DISTINCT_FROM_SERVICE_TOKEN:
        other = getattr(settings, attr, None)
        if isinstance(other, str) and other and hmac.compare_digest(other.encode(), token.encode()):
            problems.append(
                f"HANGAR_AGENT_SERVICE_TOKEN must differ from {name}: each secret is rotated "
                "and leaked independently."
            )
    return problems


def agent_auth_problems(settings: Settings) -> list[str]:
    """Why ``HANGAR_AGENT_AUTH`` cannot be honoured (G27); names variables only, never a value
    of a secret."""
    if not settings.agent_auth_valid:
        return [
            "HANGAR_AGENT_AUTH must be 'tokens' (Hangar issues agent tokens; the default) or "
            "'platform' (an authenticating platform in front of Hangar owns agent access)."
        ]
    if settings.agent_auth is AgentAuthMode.platform and settings.agent_service_token is None:
        return [
            "HANGAR_AGENT_AUTH=platform requires HANGAR_AGENT_SERVICE_TOKEN: in platform mode it "
            "is the only credential /mcp and /api/v1/agent/ accept (the platform in front of "
            "Hangar sends it). Set it, or set HANGAR_AGENT_AUTH=tokens."
        ]
    return []


def platform_peers_problems(settings: Settings) -> list[str]:
    """Why platform mode's network settings cannot be honoured (G28); names variables only.

    ``HANGAR_AGENT_PLATFORM_PEERS``: a set value must be a usable address list in any mode
    (``local`` must resolve to at least one network); platform mode requires one, because there
    it is the only thing that lets anyone reach /mcp and /api/v1/agent/ at all.
    ``HANGAR_AGENT_PLATFORM_HOST_CHECK``: ``self`` or ``off`` in any mode; in platform mode
    ``self`` needs the container's own addresses to be readable.
    """
    from hangar.auth.client_address import platform_peers_problem

    problems: list[str] = []
    platform = settings.agent_auth_valid and settings.agent_auth is AgentAuthMode.platform
    if settings.agent_platform_peers is not None:
        local = netif.local_interfaces() if settings.agent_platform_peers_local else None
        problem = platform_peers_problem(
            settings.agent_platform_peers, list(local.networks) if local else None
        )
        if problem:
            problems.append(problem)
    # Only for a valid selector: an unreadable HANGAR_AGENT_AUTH is G27's message alone.
    elif platform:
        problems.append(
            "HANGAR_AGENT_AUTH=platform requires HANGAR_AGENT_PLATFORM_PEERS: the platform's own "
            "addresses or networks (comma-separated, e.g. 10.20.0.0/24), or 'local' for the "
            "networks this container is attached to. In platform mode /mcp and /api/v1/agent/ "
            "answer only those direct peers. Set it, or set HANGAR_AGENT_AUTH=tokens."
        )
    if not settings.agent_platform_host_check_valid:
        problems.append(
            "HANGAR_AGENT_PLATFORM_HOST_CHECK must be 'self' (the default: in platform mode the "
            "Host header of an agent-path request must be one of this container's own IP "
            "addresses) or 'off'."
        )
    elif platform and settings.agent_platform_host_check:
        local = netif.local_interfaces()
        if local is None or not local.addresses:
            problems.append(
                "HANGAR_AGENT_PLATFORM_HOST_CHECK=self (the default in platform mode) needs this "
                "container's own IP addresses, and "
                + (
                    "its network interfaces could not be read (rtnetlink and /proc/net; Linux only)."
                    if local is None
                    else "it has no non-loopback address."
                )
                + " Set HANGAR_AGENT_PLATFORM_HOST_CHECK=off to go without the Host check."
            )
    return problems


def platform_network_summary(settings: Settings) -> dict[str, list[str]] | None:
    """What platform mode's ``local`` / Host check resolved to at startup, for an info log.

    Addresses and networks only (never a credential); ``None`` when neither is in use.
    """
    if settings.agent_auth is not AgentAuthMode.platform:
        return None
    uses_local = settings.agent_platform_peers_local
    if not (uses_local or settings.agent_platform_host_check):
        return None
    local = netif.local_interfaces()
    summary: dict[str, list[str]] = {}
    if uses_local:
        summary["local_networks"] = [str(n) for n in (local.networks if local else ())]
        summary["local_gateways_excluded"] = sorted(
            str(g) for g in (local.gateways if local else ())
        )
    if settings.agent_platform_host_check:
        summary["own_addresses"] = sorted(str(a) for a in (local.addresses if local else ()))
    return summary


def validate_startup(settings: Settings) -> list[str]:
    """Fail-closed startup gate (Constitution III, FR-029/FR-030/FR-031; spec 003).

    Returns a list of human-readable *warnings* to log. Raises :class:`StartupError`
    naming every variable to fix when the configuration is unsafe, ambiguous or an
    incomplete protected configuration. The rule table is
    ``specs/003-operator-access-boundary/contracts/startup-gate.md`` (G1–G28).
    """
    # Local imports: both modules import this one.
    from hangar.auth.client_address import forwarded_allow_ips_problem
    from hangar.auth.posture import startup_warnings
    from hangar.persistence.crypto import KeyStatus, classify_key

    problems: list[str] = []

    # --- selector (G1–G6) ---
    if settings.forward_auth is not None and settings.legacy_access_mode is None:
        problems.append(
            f"HANGAR_FORWARD_AUTH has an unrecognized value '{settings.forward_auth}'. "
            "Remove it and set HANGAR_ACCESS_MODE=forward-auth|oidc|disabled."
        )
    elif (
        settings.access_mode_select
        and settings.legacy_access_mode is not None
        and settings.legacy_access_mode.value != settings.access_mode_select
    ):
        problems.append(
            f"Ambiguous access mode: HANGAR_ACCESS_MODE={settings.access_mode_select} but the "
            f"legacy HANGAR_FORWARD_AUTH={settings.forward_auth} selects "
            f"'{settings.legacy_access_mode.value}'. Remove HANGAR_FORWARD_AUTH (deprecated) "
            "and keep only HANGAR_ACCESS_MODE."
        )
    elif settings.access_mode is None:
        problems.append(
            "No access mode is set. Set HANGAR_ACCESS_MODE to 'forward-auth' (identity from a "
            "reverse proxy), 'oidc' (Hangar signs you in with your identity provider) or "
            "'disabled' (local evaluation on loopback, no access control). The legacy "
            "HANGAR_FORWARD_AUTH=enabled|disabled is still read when HANGAR_ACCESS_MODE is unset."
        )
    _refuse(problems)
    mode = settings.access_mode
    if mode is None:  # unreachable: the selector checks above refused already
        raise StartupError("No access mode is set. Set HANGAR_ACCESS_MODE.")

    # --- bind (G7–G9) ---
    # disabled mode is the evaluation boundary: loopback only unless explicitly acknowledged.
    if (
        mode is AccessMode.disabled
        and not settings.binds_loopback
        and not settings.allow_public_bind
    ):
        problems.append(
            f"Access mode 'disabled' (no access control) is bound to {settings.host}, which is "
            "not loopback. Bind HANGAR_HOST=127.0.0.1, choose forward-auth or oidc, or — only "
            "when a loopback-only port publish or firewall protects it — set "
            "HANGAR_ALLOW_PUBLIC_BIND=true."
        )
    elif settings.binds_public and not settings.allow_public_bind:
        problems.append(
            f"Refusing to bind a public interface ({settings.host}) without "
            "HANGAR_ALLOW_PUBLIC_BIND=true. Bind to an internal/loopback address instead "
            "(FR-030)."
        )

    # --- forward-auth (G10–G13) ---
    if mode is AccessMode.forward_auth:
        if not settings.forward_auth_allowed_users_list:
            problems.append(
                "forward-auth requires HANGAR_FORWARD_AUTH_ALLOWED_USER: the one identity the "
                "proxy may admit. Without it every identity the proxy authenticates gets in."
            )
        if not (settings.trusted_proxy_networks or settings.trusted_proxy_secret):
            problems.append(
                "forward-auth requires proxy trust: set HANGAR_TRUSTED_PROXY_SECRET (sent by the "
                "proxy as X-Hangar-Proxy-Secret) and/or HANGAR_TRUSTED_PROXY_CIDR (the proxy's "
                "network). Without either, no identity header can be trusted."
            )
        if any(net in _ALL_ADDRESSES for net in settings.trusted_proxy_networks):
            problems.append(
                "HANGAR_TRUSTED_PROXY_CIDR covers every address (0.0.0.0/0 or ::/0), so any "
                "client could forge the identity header. Use the proxy's own network."
            )
        if settings.trusted_proxy_secret and len(settings.trusted_proxy_secret) < MIN_SECRET_LENGTH:
            problems.append(
                f"HANGAR_TRUSTED_PROXY_SECRET must be at least {MIN_SECRET_LENGTH} characters."
            )

    # --- oidc (G15–G19) ---
    if mode is AccessMode.oidc:
        missing = [
            name
            for name, value in (
                ("HANGAR_OIDC_ISSUER", settings.oidc_issuer),
                ("HANGAR_OIDC_CLIENT_ID", settings.oidc_client_id),
                ("HANGAR_OIDC_CLIENT_SECRET", settings.oidc_client_secret),
            )
            if not value
        ]
        if missing:
            problems.append("oidc requires " + ", ".join(missing) + ".")
        if not (settings.oidc_allowed_users_list or settings.oidc_allowed_groups_list):
            problems.append(
                "oidc requires HANGAR_OIDC_ALLOWED_USERS and/or HANGAR_OIDC_ALLOWED_GROUPS: who "
                "may enter. Without an allowlist every identity the IdP authenticates gets in."
            )
        session_secret = settings.session_secret or ""
        if len(session_secret) < MIN_SECRET_LENGTH:
            problems.append(
                f"oidc requires a dedicated HANGAR_SESSION_SECRET of at least "
                f"{MIN_SECRET_LENGTH} characters (it signs the login cookie)."
            )
        elif settings.secret_key and session_secret == settings.secret_key:
            problems.append(
                "HANGAR_SESSION_SECRET must differ from HANGAR_SECRET_KEY: the session key and "
                "the credential-encryption key are rotated independently."
            )
        if (
            settings.oidc_verify_ssl
            and settings.oidc_ca_bundle
            and not Path(settings.oidc_ca_bundle).is_file()
        ):
            problems.append(
                f"HANGAR_OIDC_CA_BUNDLE points to a missing file: {settings.oidc_ca_bundle}. "
                "Provide a readable PEM CA bundle, or unset it to use the default trust store."
            )
        if (
            settings.session_cookie_secure
            and settings.oidc_redirect_url
            and settings.oidc_redirect_url.lower().startswith("http://")
        ):
            problems.append(
                "HANGAR_OIDC_REDIRECT_URL is http:// but the session cookie is Secure, so the "
                "browser would never return it. Use the https:// URL (or, for local http "
                "testing only, HANGAR_SESSION_COOKIE_SECURE=false)."
            )

    # --- encryption key (G20–G22) ---
    if classify_key(settings.secret_key) is KeyStatus.unusable:
        problems.append(
            f"HANGAR_SECRET_KEY is not a Fernet key and is shorter than {MIN_SECRET_LENGTH} "
            "characters, so it cannot protect stored credentials. Generate one with "
            "python -c 'from cryptography.fernet import Fernet; "
            "print(Fernet.generate_key().decode())'. To keep reading data stored under the "
            "old value, move it to HANGAR_SECRET_KEY_PREVIOUS."
        )
    if settings.secret_key_previous and not settings.secret_key:
        problems.append(
            "HANGAR_SECRET_KEY_PREVIOUS is set but HANGAR_SECRET_KEY is not: set the new key "
            "to rotate to."
        )

    # --- persistence (G24): discrete Postgres selection is fail-closed on a missing secret.
    if settings.use_postgres and not settings.postgres_password:
        problems.append(
            "HANGAR_POSTGRES_HOST is set but HANGAR_POSTGRES_PASSWORD is missing. Provide the "
            "password (or unset HANGAR_POSTGRES_HOST to use SQLite)."
        )

    # --- agent service token (G25) ---
    problems.extend(service_token_problems(settings))

    # --- agent auth mode (G27) ---
    problems.extend(agent_auth_problems(settings))

    # --- platform peers (G28) ---
    problems.extend(platform_peers_problems(settings))

    # --- forwarded client address (G26) ---
    forwarded_problem = forwarded_allow_ips_problem(settings.forwarded_allow_ips)
    if forwarded_problem:
        problems.append(forwarded_problem)

    _refuse(problems)

    warnings = startup_warnings(settings)
    if settings.use_postgres:
        warnings.append(
            f"Persistence: Postgres selected via HANGAR_POSTGRES_* "
            f"({settings.postgres_user}@{settings.postgres_host}:{settings.postgres_port}/"
            f"{settings.postgres_db})."
        )
    return warnings


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def set_settings(settings: Settings) -> None:
    """Override the process settings (used by tests)."""
    global _settings
    _settings = settings
