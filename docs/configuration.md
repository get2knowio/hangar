# Configuration reference

Every Hangar setting is an environment variable with the `HANGAR_` prefix; there is no in-app
configuration screen. This page is the complete reference: a test
(`backend/tests/unit/test_settings_trace.py`) fails when the application reads a setting that
is not listed here or in [`deploy/.env.example`](../deploy/.env.example), and when either
documents a setting the application does not read.

For how the settings fit together — access modes, providers, backup — start with the
[operator guide](operator-guide.md). This page describes `main`; the newest
published release is 0.5.4, and 0.3.11 and earlier predate the access-mode settings
([README → Status and versions](../README.md#status-and-versions)).

## Variables

The commented example file is [`deploy/.env.example`](../deploy/.env.example).

| Variable | Required | Default | Purpose |
|----------|----------|---------|---------|
| `HANGAR_ACCESS_MODE` | **yes**¹ | — (example compose: `disabled`) | `forward-auth` \| `oidc` \| `disabled`. The canonical access-mode selector. |
| `HANGAR_FORWARD_AUTH` | no¹ | — | **Deprecated** legacy selector: `enabled` (=forward-auth) or `disabled`. Read only when `HANGAR_ACCESS_MODE` is unset; a disagreeing value refuses startup. |
| `HANGAR_FORWARD_AUTH_USER_HEADER` | no | `Remote-User` | Identity header the proxy injects. Authentik: `X-authentik-username`. |
| `HANGAR_FORWARD_AUTH_ALLOWED_USER` | forward-auth | — | The single identity admitted; required in forward-auth. |
| `HANGAR_TRUSTED_PROXY_CIDR` | forward-auth⁴ | — | Identity header trusted only from this CIDR — the proxy network's own subnet (FR-030). `0.0.0.0/0` is refused. |
| `HANGAR_TRUSTED_PROXY_SECRET` | forward-auth⁴ | — | Shared secret (≥32 chars) the proxy sends as `X-Hangar-Proxy-Secret`. |
| `HANGAR_OIDC_ISSUER` | oidc | — | OIDC issuer base URL (discovery `…/.well-known/openid-configuration`). |
| `HANGAR_OIDC_CLIENT_ID` / `HANGAR_OIDC_CLIENT_SECRET` | oidc | — | Confidential-client credentials registered at your IdP. |
| `HANGAR_OIDC_REDIRECT_URL` | recommended (oidc) | derived | e.g. `https://hangar.<domain>/auth/callback`. Set it behind TLS, or list the proxy in `HANGAR_FORWARDED_ALLOW_IPS` so the derived one follows `X-Forwarded-Proto`. |
| `HANGAR_OIDC_SCOPES` | no | `openid email profile` | Scopes requested at login. |
| `HANGAR_OIDC_USERNAME_CLAIM` | no | `email` | ID-token claim used as the audit actor. |
| `HANGAR_OIDC_ALLOWED_USERS` / `HANGAR_OIDC_ALLOWED_GROUPS` | oidc (one) | — | Who may enter (email/sub, or group via `HANGAR_OIDC_GROUPS_CLAIM`). At least one is required in oidc. |
| `HANGAR_OIDC_GROUPS_CLAIM` | no | `groups` | ID-token claim carrying group names. |
| `HANGAR_OIDC_CA_BUNDLE` | private CA | — | PEM bundle to trust for IdP TLS (discovery/JWKS/token); must be a readable file. |
| `HANGAR_OIDC_VERIFY_SSL` | no | `true` | `false` disables IdP TLS verification (insecure, warns loudly). |
| `HANGAR_OIDC_POST_LOGOUT_REDIRECT_URL` | no | — | Optional RP-initiated logout target at the IdP. |
| `HANGAR_SESSION_SECRET` | oidc² | — | Signs the session cookie: ≥32 characters, different from `HANGAR_SECRET_KEY`. Rotating it signs everyone out. |
| `HANGAR_SESSION_MAX_AGE_SECONDS` / `HANGAR_SESSION_COOKIE_SECURE` | no | `28800` / `true` | Session lifetime; set `_SECURE=false` only for local http dev. |
| `HANGAR_SESSION_COOKIE_NAME` | no | `hangar_session` | Name of the OIDC session cookie (rarely changed). |
| `HANGAR_ALLOW_PUBLIC_BIND` | container | unset (Compose: `true`) | Acknowledges a public bind (any mode) or a non-loopback bind in `disabled`; otherwise refused. A wildcard bind (`0.0.0.0`/`::`) is public only if an interface it covers is, so an authenticated mode in a bridge-networked container does not need it. |
| `HANGAR_OPERATOR` | no | `local-operator` | Audit actor used in `disabled` mode. |
| `HANGAR_SECRET_KEY` | **yes** (real providers) | — | Fernet key; encrypts every stored secret at rest (FR-032). Without it no credential can be stored (409); a non-Fernet value must be ≥32 chars. |
| `HANGAR_SECRET_KEY_PREVIOUS` | rotation | — | The previous key, decrypt-only; at startup every stored secret is re-encrypted under `HANGAR_SECRET_KEY`. |
| `HANGAR_BASE_URL` | recommended (Connect with GitHub) | derived | Instance browser URL for the GitHub App manifest callbacks. LAN/VPN URLs are valid (browser redirects; no inbound). |
| `HANGAR_GITHUB_APP_PUBLIC` | no | `false` | Register the Connect-with-GitHub App as **public** so it can be installed on your orgs, not just your personal account (one connection per org). "Public" ≠ Marketplace-listed; Hangar still solely holds the key. Applies to newly created Apps only. |
| `HANGAR_HOST` / `HANGAR_PORT` | no | `127.0.0.1` / `8000` (image: `0.0.0.0`) | The address `python -m hangar` binds, and the one the startup gate checks. |
| `HANGAR_FORWARDED_ALLOW_IPS` | behind a proxy⁵ | `127.0.0.1` | Peers whose `X-Forwarded-For` / `X-Forwarded-Proto` Hangar believes: comma-separated IP addresses and CIDR networks, or `*` (uvicorn's `forwarded_allow_ips`). Malformed values refuse startup (G26). |
| `HANGAR_POSTGRES_HOST` | no | unset | Set to switch to Postgres (takes precedence over `HANGAR_DATABASE_URL`). |
| `HANGAR_POSTGRES_PASSWORD` | with `_HOST` | — | Postgres password; required when `HANGAR_POSTGRES_HOST` is set (fail-closed). |
| `HANGAR_POSTGRES_PORT` / `HANGAR_POSTGRES_DB` / `HANGAR_POSTGRES_USER` | no | `5432` / `hangar` / `hangar` | Remaining Postgres connection parts. |
| `HANGAR_POSTGRES_SSLMODE` | no | unset | libpq sslmode (`require`/`verify-full`/…), forwarded to asyncpg's `ssl` arg. |
| `HANGAR_DATABASE_URL` | no | `sqlite+aiosqlite:///./hangar.db` | Full SQLAlchemy URL escape hatch (used only when no `HANGAR_POSTGRES_HOST`). |
| `HANGAR_POLL_INTERVAL_SECONDS` | no | `300` | Per-connection poll ceiling (ETag/webhook-driven). |
| `HANGAR_STALE_AFTER_SECONDS` | no | `900` | Age after which a cached snapshot is flagged "stale" in the UI. |
| `HANGAR_SYNC_REPOS_PER_CYCLE` | no | `100` | Max repos interrogated per connection per poll cycle; larger connections rotate least recently attempted first. Raise it for fleets over ~100 repos per connection that should refresh every cycle (see [sync-cost.md](sync-cost.md)). |
| `HANGAR_DISCOVERY_MAX_REPOS` | no | `5000` | Repo-listing cap per connection; reaching it marks the listing partial (nothing is pruned). |
| `HANGAR_SYNC_QUOTA_SHARE` | no | `0.8` | Share of a connection's provider-reported hourly request quota the poller may spend. A cycle stops interrogating after `quota × share × poll interval ÷ 3600` quota-consuming requests (304s excluded) or once the provider reports `quota × (1 − share)` or fewer left; the rest is deferred. GitHub (5,000/h) at the defaults: ≤ ~333 per 5-minute cycle, ~4,000/h, 1,000 kept in reserve. Providers that report no quota (Gitea) are bounded by `HANGAR_SYNC_REPOS_PER_CYCLE` only. Per-repo cost and the arithmetic: [sync-cost.md](sync-cost.md). |
| `HANGAR_BULK_WRITES` | no | `false` | Bulk remediation (spec 011); off by default for the beta until a real-provider bulk run (#235) is recorded. `false` keeps planning a bulk run (read-only preview of every target) but refuses confirm/resume/retry (409 `bulk_writes_disabled`); single-repo remediation is unaffected. The beta fallback switch. See [remediation-bulk.md](remediation-bulk.md). |
| `HANGAR_BULK_CONCURRENCY` | no | `2` | Connections a bulk run works on in parallel (1–8). One target per connection at a time; a connection's remaining targets are deferred at half the poller's quota reserve. |
| `HANGAR_GITHUB_HTTP_TIMEOUT_SECONDS` | no | `30` | Per-request timeout for provider calls, so one hung request can't stall the poll cycle. |
| `HANGAR_GITHUB_MAX_CONCURRENCY` | no | `8` | Max concurrent provider sub-requests per repo interrogation (lower it if you hit GitHub's secondary rate limit). |
| `HANGAR_WEBHOOK_SECRET` | no | — | HMAC secret for inbound provider webhooks; webhooks are refused (fail-closed) when unset. |
| `HANGAR_AGENT_ACCESS` | no | `false` | **Default** for the opt-in MCP agent channel (spec 008). When the channel is on, the MCP endpoint `/mcp` and `/api/v1/agent/` accept operator-issued, scoped, expiring agent tokens (bearer header only); refused otherwise. Opens no other path and weakens no gate. It is no longer the only switch: an operator can turn the channel on or off on **Providers → Agent access**, and that stored choice wins over this variable (read on every agent request, no restart) until `HANGAR_AGENT_ACCESS_LOCKED` is set. With nothing switched in Hangar, this variable decides exactly as before. **Once a choice is stored, unsetting this variable no longer closes the channel** — only the switch or `HANGAR_AGENT_ACCESS_LOCKED` does. A stored choice that is unreadable refuses the channel (it never falls back to this variable). See [agent-mcp.md](agent-mcp.md#enable-it). |
| `HANGAR_AGENT_ACCESS_LOCKED` | no | `false` | Host-operator lock for the agent channel. When `true`, `HANGAR_AGENT_ACCESS` is final: a choice made in Hangar is ignored and the switch on the Providers screen is refused (shown as "locked by the host operator"). Use it with `HANGAR_AGENT_ACCESS=false` to forbid agent access on this host. Only takes control away from the UI; it never opens anything. The lock does not delete a stored choice: **removing the lock brings it back**, and while the lock is on and the stored choice disagrees with the locked value, startup logs a warning saying so. |
| `HANGAR_AGENT_SERVICE_TOKEN` | no | — | One long-lived, **read-only** bearer secret for an MCP front end or other trusted service (Hangar knows nothing about which one). Accepted as `Authorization: Bearer <token>` exactly where agent tokens are — `/mcp` and `/api/v1/agent/`, same middleware branch, same forward-auth trusted-proxy and identity checks — and only while agent access is on (refused with 403 `agent_access_disabled` while it is off or locked off). It holds `findings:read` over every connection — plus `verify` only with `HANGAR_AGENT_SERVICE_TOKEN_VERIFY=true` — and **never `fix:pr`**, whatever `HANGAR_AGENT_FIX_PR` says; it is never accepted on any other route, so it cannot issue or revoke tokens or switch agent access. Compared in constant time and redacted from logs; Providers → Agent access shows only whether it is configured. **Refuses to start** if set and shorter than 32 characters, containing a space, control or non-ASCII character, with fewer than 10 different characters, shaped like an issued agent token (starts with `hgr_`), or equal to `HANGAR_SECRET_KEY`, `HANGAR_SECRET_KEY_PREVIOUS`, `HANGAR_SESSION_SECRET`, `HANGAR_TRUSTED_PROXY_SECRET`, `HANGAR_OIDC_CLIENT_SECRET`, `HANGAR_WEBHOOK_SECRET` or `HANGAR_POSTGRES_PASSWORD` (startup gate G25); generate one with `openssl rand -hex 32`. Hangar's own `hangar-fix` client does not use it (it accepts only issued `hgr_at_…` tokens). Empty = unset. It does not expire and cannot be revoked in Hangar: **rotate** by changing it and restarting (the old value stops working at once); remove it by unsetting it. See [agent-mcp.md](agent-mcp.md#service-token-for-an-mcp-front-end). |
| `HANGAR_AGENT_SERVICE_TOKEN_VERIFY` | no | `false` | Let `HANGAR_AGENT_SERVICE_TOKEN` also call `hangar_verify_fix` (the `verify` scope). A verification is **not** passive: it makes a fresh provider read of one repository and writes the result as that repository's stored evaluation (what the UI shows) — "read-only" means the token cannot change anything on the provider, not that it causes no provider traffic. Because the service token reaches every connection, it is off by default; when on, the service token may start at most `HANGAR_AGENT_SERVICE_TOKEN_VERIFY_BUDGET` (default 10) verifications per 10 minutes across all repositories, on top of the per-repository bounds (one in flight; 60 s cooldown — a service-token verification cools a repository down only for the service token, so it never blocks issued tokens' verifications) and the instance-wide cap of 4 verifications in flight. `true`/`false`; has no effect without `HANGAR_AGENT_SERVICE_TOKEN`. This is the **default** until an operator stores the service token's scope on Providers → Agent access (which connections it may read — all, or a chosen list — and whether it may verify); the stored scope then wins (unless `HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED=true`), and a stored scope Hangar cannot read reaches no connection and may not verify (fail closed). Providers → Agent access says whether verify is allowed. See [agent-mcp.md](agent-mcp.md#service-token-for-an-mcp-front-end). |
| `HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED` | no | `false` | Make `HANGAR_AGENT_SERVICE_TOKEN_VERIFY` final, like `HANGAR_AGENT_ACCESS_LOCKED` for the switch: a verify choice stored in Hangar is ignored (not deleted), Providers → Agent access shows the lock and disables the verify control, and `PUT /api/v1/access/agent-access/service-token` refuses a different verify with 409 `service_token_verify_locked` (the connections can still be scoped). It only takes control away from the UI. `true`/`false`. |
| `HANGAR_AGENT_PLATFORM_RATE_LIMIT` | no | `600` | Requests per minute to `/mcp` and `/api/v1/agent/` for `HANGAR_AGENT_SERVICE_TOKEN`, counted for all of its callers together, in either `HANGAR_AGENT_AUTH` mode (an issued agent token keeps 120 per minute). Behind an authenticating platform every user arrives as the service token, so per-user throttling is the platform's job; this bounds the platform as a whole. 1–10000; anything else refuses to start. See [agent-mcp.md](agent-mcp.md#behind-an-authenticating-platform-hangar_agent_authplatform). |
| `HANGAR_AGENT_SERVICE_TOKEN_VERIFY_BUDGET` | no | `10` | Verifications the service token may start per 10 minutes, across all repositories, on top of the per-repository bounds. Shared by every caller behind the service token. 1–200; anything else refuses to start. |
| `HANGAR_AGENT_AUTH` | no | `tokens` | Who owns agent identity and access. `tokens`: Hangar issues scoped, expiring agent tokens on Providers → Agent access (the service token is optional). `platform`: Hangar runs behind an authenticating platform — an MCP gateway or identity-aware proxy — that decides who may use the agent channel. Hangar then issues no agent tokens (`POST /api/v1/access/agent-tokens` answers 409 `agent_tokens_platform_managed`), honours none issued earlier (they are refused exactly like an unknown token — the same 401 — and listed as suspended, `platform_managed`, so they can be revoked), and `/mcp` and `/api/v1/agent/` accept only `HANGAR_AGENT_SERVICE_TOKEN`. **Refuses to start** in `platform` mode without `HANGAR_AGENT_SERVICE_TOKEN` (startup gate G27) or `HANGAR_AGENT_PLATFORM_PEERS` (G28), or on any value other than `tokens`/`platform` (G27). In `platform` mode the agent paths answer only the platform (`HANGAR_AGENT_PLATFORM_PEERS`, no forwarding headers, `HANGAR_AGENT_PLATFORM_HOST_CHECK`; anyone else gets exactly what an unknown path gets) and the Agent access screen shows no MCP URL: all agent access goes through the platform. The agent-access switch and the service token's scope still apply. See [agent-mcp.md](agent-mcp.md#behind-an-authenticating-platform-hangar_agent_authplatform). |
| `HANGAR_AGENT_PLATFORM_PEERS` | with `HANGAR_AGENT_AUTH=platform` | — | The platform's own addresses or networks: comma-separated IP addresses and CIDR networks (host bits clear; an IPv4-mapped entry is read as its IPv4 address), and/or `local` — the networks of this container's own non-loopback interfaces, read once at startup and logged at `info` (`agent.platform_network`). **`local` includes every other container on those networks**, a reverse proxy among them; the forwarding-header rule and `HANGAR_AGENT_PLATFORM_HOST_CHECK` are what keep a relaying proxy out. In platform mode `/mcp` and `/api/v1/agent/` answer **only** requests whose direct peer (the TCP connection, never `X-Forwarded-For`) is in this list; anyone else is handled exactly as a request for a path Hangar does not have (routed to an unknown path of the same shape, so the same status, body and headers: the access mode's refusal, the SPA's answer or the router's 404), before any token check, agent-access read or failed-authentication count. Needs uvicorn's `proxy_headers` off, as the launcher sets it. **Refuses to start** in platform mode without it, and in any mode on `*`, a malformed entry, anything covering every address (`0.0.0.0/0`, `::/0`, pieces that collapse to them, an IPv6 network holding `::ffff:0:0/96`), or a `local` that cannot be read (not Linux) or names no network (startup gate G28). Ignored in `tokens` mode. Empty = unset. Never shown by the API (only `platform_peers_configured`). See [agent-mcp.md](agent-mcp.md#behind-an-authenticating-platform-hangar_agent_authplatform). |
| `HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED` | no | `false` | Platform mode only. Off: a request to `/mcp` or `/api/v1/agent/` carrying a proxy-forwarding header — `X-Forwarded-For`, `X-Forwarded-Host`, `X-Forwarded-Proto`, `X-Forwarded-Port`, `X-Forwarded-Prefix`, `X-Forwarded-Server`, `Forwarded`, `X-Real-IP`, `Via`, `CF-Connecting-IP`, `True-Client-IP`, `X-Client-IP`, `X-Cluster-Client-IP`, `Fastly-Client-IP` — is answered as an unknown path even from a platform peer: that is a proxy relaying outside traffic, and the reverse proxy serving the UI often shares a network with the platform. Best effort: a proxy can be configured to send none of them. `true`, for a platform that adds such headers itself: they are admitted from platform peers, except from one that is also in `HANGAR_FORWARDED_ALLOW_IPS` or `HANGAR_TRUSTED_PROXY_CIDR` (the reverse proxy). |
| `HANGAR_AGENT_PLATFORM_HOST_CHECK` | no | `self` | Platform mode only. `self`: a request to `/mcp` or `/api/v1/agent/` must carry one `Host` header that is an IP literal, optionally with a port (`172.18.0.5:8000`, `[fd00::5]:8000`), equal to one of this container's own non-loopback addresses — what a platform addressing the container directly sends; anything else (a hostname, as a reverse proxy relaying a public request sends) is answered as an unknown path. `off`: no Host check. **Refuses to start** on any other value (G28), and in platform mode with `self` when the container's own addresses cannot be read (not Linux) or there are none. Empty = unset. |
| `HANGAR_AGENT_FIX_PR` | no | `false` | Agent fix PRs (spec 012). When `true` (with agent access on), an operator may issue a `fix:pr` agent token (explicit repository list, at most 30 days) whose agent can open a fix PR bound to the exact previewed change (`hangar_open_fix_pr`). Never a push, merge or settings write. Checked on every request. See [agent-mcp.md](agent-mcp.md). |
| `HANGAR_AGENT_FIX_PR_PER_TOKEN_DAILY` | no | `10` | Agent fix-PR attempts per token per rolling 24 h (1-100). |
| `HANGAR_AGENT_FIX_PR_PER_REPO_HOURLY` | no | `3` | Agent fix-PR attempts per repository (per connection) per rolling hour, across all tokens (1-20). |
| `HANGAR_SEED_DEMO_DATA` | no | `false` | Load sample fixtures on first boot (offline demo). Production runs against real connections. |
| `HANGAR_ISOLATE_PROVIDERS` | no | `false` | Restore drill: live connections never contact their providers (sync, remediation, repo listing, GitHub App flow and connection removal are refused) and the poller does not start. Only restricts; an unreadable value refuses to start. See [operations/recovery-drill.md](operations/recovery-drill.md). |
| `HANGAR_STATIC_DIR` | no³ | — (image: `/app/static`) | Directory of the built SPA served at `/`. Set by the container image; don't override in a container. |
| `HANGAR_DOMAIN` | compose | `example.com` | Base domain for the Traefik router rule; used by `docker-compose.yml` only. |
| `HANGAR_IMAGE` | compose | `ghcr.io/get2knowio/hangar:latest` | Image reference; used by `docker-compose.example.yml` only. **Set it to a version tag plus digest** (`ghcr.io/get2knowio/hangar:<version>@sha256:<digest>`): the `latest` default is not a reliable pointer today ([operator guide → Install a pinned image](operator-guide.md#install-a-pinned-image)). |

¹ Exactly one access mode must be chosen with `HANGAR_ACCESS_MODE` (the deprecated
`HANGAR_FORWARD_AUTH` is read only when it is unset). If none is set, or the two disagree,
Hangar refuses to start (fail-closed, FR-029).
² `oidc` mode requires a dedicated session-signing secret; there is no fallback to
`HANGAR_SECRET_KEY`.
³ Required only when running the backend **outside** a container (it must point at the built
SPA, e.g. `frontend/dist`); the container image sets it for you.
⁴ forward-auth needs at least one of `HANGAR_TRUSTED_PROXY_SECRET` / `HANGAR_TRUSTED_PROXY_CIDR`.
⁵ Behind a reverse proxy on another address (Traefik, Caddy or nginx in its own container),
every connection comes from the proxy. Set `HANGAR_FORWARDED_ALLOW_IPS` to the proxy's address
or network (e.g. `172.30.5.0/24`) so the failed-authentication throttle on the agent paths, the
logs and the derived redirect URLs see the real client and scheme. Left at the default, every
client behind the proxy shares one throttle budget — one client sending 30 bad bearers in a
minute locks all agent users out for the rest of that minute. Use `*` only when Hangar's port
is reachable solely through the proxy: `*` believes the header from **any** peer, so a client
that can reach Hangar directly could name any address and pick its own throttle bucket. Trust
decisions never follow the header: `HANGAR_TRUSTED_PROXY_CIDR` is always checked against the
connection's own peer, so listing the proxy here does not weaken forward-auth.

## Generate and rotate the credential-encryption key

```bash
openssl rand -base64 32 | tr '+/' '-_'
# or, with Python and the `cryptography` package installed:
python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

Both print a Fernet key (32 random bytes, URL-safe base64, 44 characters). Put the output in `HANGAR_SECRET_KEY`. To replace it, move the old value to
`HANGAR_SECRET_KEY_PREVIOUS`, put a new key in `HANGAR_SECRET_KEY`, and restart: every stored
secret (tokens, App keys, webhook and client secrets) is re-encrypted under the new key and
the log reports counts only. Remove the previous key once **Providers & access** shows no
unreadable credentials. A credential that neither key can read is shown as `unreadable`; it
is never used, simulated or replaced by an anonymous call — replace it from the connection.

Live and demo connections are separate: a connection must be created with a credential,
and the sample fixtures from `HANGAR_SEED_DEMO_DATA=true` are labeled **Demo**, are served
by the offline simulator only, and cannot be given a live credential.
