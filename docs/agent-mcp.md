# Agent access over MCP (specs 008, 016)

Hangar can let a coding agent (Claude Code, Codex, or any MCP client) diagnose one repository
from its checkout and verify a fix, without ever giving the agent a provider credential. Hangar
serves MCP itself, over streamable HTTP, at **`https://<your-hangar>/mcp`**. The agent connects
there with a scoped agent token sent as `Authorization: Bearer hgr_at_…` on every request.
There is nothing to install on the agent's machine for the tools themselves.

It offers four read tools, plus one opt-in write tool:

| Tool | Scope | What it does |
|---|---|---|
| `hangar_resolve_repo` | `findings:read` | Maps the checkout's Git remote to a repository in the token's synced inventory. It never contacts the remote's host. |
| `hangar_list_findings` | `findings:read` | Lists Hangar's cached findings for one repository, from one consistent evaluation. They are the same determinations and score as the repo-detail screen. |
| `hangar_get_fix_plan` | `findings:read` | Explains one finding: the rule, what was observed, policy, constraints, validation, and suggestions (labelled as such). |
| `hangar_verify_fix` | `verify` | Starts one bounded fresh provider read of that repository and reports before/after for each check. |
| `hangar_open_fix_pr` | `fix:pr` | Opens the exact fix pull request Hangar previewed in `hangar_get_fix_plan`, through the operator's own remediation path. Off unless `HANGAR_AGENT_FIX_PR=true`. See [Agent fix PRs](#agent-fix-prs-spec-012). |

To have an agent fix findings end to end (assess, prepare a local patch, or open one PR) with
these read-only tools, see [agent-workflow.md](agent-workflow.md) (spec 010).

The real-repository acceptance demo is tracked in
[#221](https://github.com/get2knowio/hangar/issues/221).

## Enable it

The channel is off unless you turn it on. Turn it on (or off) from inside Hangar, on
**Providers → Agent access**: the **Agent access (MCP)** switch asks you to confirm, shows the
endpoint URL agents connect to (in platform mode, instead, that the agent paths answer only the
platform's network), and takes effect on the next agent request, with no restart.
Each change is recorded in the audit log (Providers → audit) with who made it and when, and the
screen shows where the current state comes from.

`HANGAR_AGENT_ACCESS` is the **default** until someone uses the switch:

```bash
HANGAR_AGENT_ACCESS=true   # deploy/.env, then restart Hangar
```

| Situation | What decides |
|---|---|
| Nothing switched in Hangar yet | `HANGAR_AGENT_ACCESS` (default `false`) — an existing install behaves exactly as before |
| Switched in Hangar | the stored choice, which wins over `HANGAR_AGENT_ACCESS` and survives restarts |
| Stored choice unreadable (the row holds something other than `true`/`false`) | nobody: the channel is **refused** (fail closed; the variable is not consulted) and the screen says so — switch it, or pin it, to store a valid choice |
| `HANGAR_AGENT_ACCESS_LOCKED=true` | `HANGAR_AGENT_ACCESS` only; the switch shows "locked by the host operator" and refuses changes |

**Once a choice is stored, `HANGAR_AGENT_ACCESS` no longer changes the channel** — unsetting it
does not close it, setting it does not open it. Only the switch, or the lock, does. While the
state still follows the variable, the screen offers **Pin on** / **Pin off**: it stores the state
in effect (audited as "Agent access pinned on/off"), so a later change of the variable by an
installer cannot open or close the channel behind your back. Asking for the choice that is
already stored changes nothing and writes no audit entry.

**The lock hides a stored choice; it does not delete it.** Removing `HANGAR_AGENT_ACCESS_LOCKED`
brings back whatever was stored before (or while) it was set. When the lock is on and the stored
choice disagrees with the locked value, Hangar logs a `startup.warning` saying so at every
start. If that stored choice is not what you want, switch it right after unlocking — or set it
before you lock.

The lock is for a host operator who wants the decision kept out of the UI — for example a
forward-auth deployment whose proxy does not route `/mcp`, or a policy of no agent access on this
host. `HANGAR_AGENT_ACCESS=false` with `HANGAR_AGENT_ACCESS_LOCKED=true` forbids the channel;
the lock never opens anything by itself. The same switch is available as
`GET`/`PUT /api/v1/access/agent-access` (behind the normal access boundary; an agent token is
never accepted there).

**Turning it off** refuses every agent request on the next call — `/mcp` and `/api/v1/agent/`
answer 403 `agent_access_disabled` — and no token can be issued. Existing tokens are
**suspended, not deleted**: the token list shows them as `suspended`, and they work again if the
channel is turned back on (unless they expired or were revoked meanwhile). Revoke a token to end
it for good.

When it is on, `/api/v1/access` reports an `agent-access` warning, so the channel is always
visible in the access posture.

The agent channel is exactly two places, and nothing else accepts an agent token:

| Path | What | Credential |
|---|---|---|
| `/mcp` (exact path) | the MCP endpoint agents connect to | agent token, or the [service token](#service-token-for-an-mcp-front-end) (`Authorization: Bearer`) |
| `/api/v1/agent/` (prefix) | the same data as typed REST (OpenAPI); used by tooling and tests | agent token, or the service token (`Authorization: Bearer`) |

Both pass through the same access middleware as the UI, in the same branch: the channel must be
enabled, forward-auth's trusted proxy is still required, and the token is checked on every
request (revocation, expiry, access mode, issuer allowlist, per-token rate limit). A browser
session or cookie never opens either path, and a token is never read from a URL.

**Forward-auth deployments.** Agents cannot do a browser login, so agent calls carry no SSO
session. Your proxy must therefore route **`/mcp`** and **`/api/v1/agent/`** to Hangar
**without** the forward-auth (SSO) middleware, but still over the same trusted path: the same
proxy, with the same `HANGAR_TRUSTED_PROXY_CIDR` and `X-Hangar-Proxy-Secret` header
(`HANGAR_TRUSTED_PROXY_SECRET`). Bypassing SSO does **not** make these paths open: Hangar refuses
an agent request that does not come from the trusted proxy, and every request still needs the
agent token.

Because nothing on the agent routes authenticates the user, those routes **must remove the
identity header** (`HANGAR_FORWARD_AUTH_USER_HEADER`, default `Remote-User`) from client
requests. Hangar refuses an agent request that carries a non-allowed identity. However,
Hangar cannot tell which proxy router forwarded a request. If a proxy ever matched the agent
route on one spelling of a path and forwarded another (for example `/api/v1/agent/../…`), a
client-supplied identity header would otherwise reach an operator route. Here is a Traefik
example: a second router with a higher priority, no SSO middleware, and a headers middleware
that clears the identity and sets the proxy secret. An empty value removes the header. Match
`/mcp` with `Path` (exact), not `PathPrefix`.

```yaml
labels:
  - traefik.http.routers.hangar-agent.rule=Host(`hangar.lan`) && (Path(`/mcp`) || PathPrefix(`/api/v1/agent/`))
  - traefik.http.routers.hangar-agent.priority=100
  - traefik.http.routers.hangar-agent.middlewares=hangar-agent-headers   # NOT the SSO middleware
  - traefik.http.middlewares.hangar-agent-headers.headers.customrequestheaders.Remote-User=
  - traefik.http.middlewares.hangar-agent-headers.headers.customrequestheaders.X-Hangar-Proxy-Secret=${HANGAR_TRUSTED_PROXY_SECRET}
```

For a proxy configured by path lists (for example a `bypassPaths`-style forward-auth exemption),
list `/mcp` and `/api/v1/agent/` and nothing broader, and still strip the identity header on
them.

Owner review: this proxy rule is the one deployment change the agent channel requires. It is
the reason the channel is opt-in.

**OIDC deployments.** `/mcp` and `/api/v1/agent/` accept only the bearer token. Session cookies
are ignored there.

## Issue a token

(Not available with `HANGAR_AGENT_AUTH=platform`: see
[Behind an authenticating platform](#behind-an-authenticating-platform-hangar_agent_authplatform).)

On **Providers → Agent access**, name the token, pick the connections it may read, tick
"Allow verify" only if the agent should be able to trigger re-reads, and choose an expiry
(at most 90 days). Copy the token right away. Hangar stores only its SHA-256 digest and
cannot show it again.

## Configure the agent

The endpoint is `https://<your-hangar>/mcp` (the URL you use for Hangar, plus `/mcp`; behind
forward-auth, the proxy URL). The transport is MCP **streamable HTTP**. The token goes in an
`Authorization: Bearer` header — never in the URL, and never in a file inside a repository.
Use `https://`; plain `http://` only to a loopback address.

Keep the token in your environment or a private file, for example:

```bash
export HANGAR_MCP_TOKEN='hgr_at_…'        # in your shell profile, not in a repository
```

**Claude Code**

```bash
claude mcp add --transport http --scope user hangar https://hangar.lan/mcp \
  --header "Authorization: Bearer $HANGAR_MCP_TOKEN"
```

This stores the header value in your user configuration (`~/.claude.json`). To keep the token
out of every configuration file, use a `.mcp.json` entry that expands the variable when Claude
Code starts:

```json
{
  "mcpServers": {
    "hangar": {
      "type": "http",
      "url": "https://hangar.lan/mcp",
      "headers": { "Authorization": "Bearer ${HANGAR_MCP_TOKEN}" }
    }
  }
}
```

**Codex** (`~/.codex/config.toml`)

```toml
[mcp_servers.hangar]
url = "https://hangar.lan/mcp"
bearer_token_env_var = "HANGAR_MCP_TOKEN"
```

**Any other MCP client**: streamable HTTP, `POST https://<your-hangar>/mcp`, header
`Authorization: Bearer <token>`. Hangar runs the transport **stateless** with JSON responses:
every request is authenticated on its own, there is no `Mcp-Session-Id`, and `GET`/`DELETE` on
`/mcp` answer 405. A request that carries an `Origin` header (a web page) is refused.

Check the connection: the client should list Hangar's tools. If it reports an HTTP error
instead, the response body names the reason — `invalid_token` (401), `agent_access_disabled`,
`untrusted_peer` (403: not through the trusted proxy, or sent from a browser) or
`rate_limited` (429). With `HANGAR_AGENT_AUTH=platform`, an answer without an agent error
code (a 404, or whatever an unknown path gets on your install) means the request did not come
directly from `HANGAR_AGENT_PLATFORM_PEERS`, carried a forwarding header, or named a Host that
is not the container's own address (see [Behind an authenticating platform](#behind-an-authenticating-platform-hangar_agent_authplatform)).

A private CA: point your client's TLS trust at it (for Node-based clients such as Claude Code,
`NODE_EXTRA_CA_CERTS`).

## Migrating from `hangar-mcp` (the stdio adapter)

Hangar releases up to 0.3.11 shipped a local stdio adapter, `hangar-mcp`, installed with
`pip install 'hangar[mcp]'`. It is gone: Hangar serves MCP itself.

1. Upgrade Hangar. Agent access, tokens and scopes are unchanged; existing tokens keep working.
2. Behind forward-auth, add `/mcp` (exact path) to the proxy route that already bypasses SSO
   for `/api/v1/agent/` (see the Traefik example above).
3. Replace the client entry: remove the `command: hangar-mcp` server (and its
   `HANGAR_MCP_URL`/`HANGAR_MCP_TOKEN_FILE` env) and add the HTTP entry above. The URL is your
   old `HANGAR_MCP_URL` plus `/mcp`.
4. Optionally `pip uninstall hangar` on the agent machine if you used it only for `hangar-mcp`.
   `hangar-fix` (the fix workflow, [agent-workflow.md](agent-workflow.md)) still ships in the
   `hangar` package and now talks to `/mcp`, with the same `HANGAR_MCP_URL` and
   `HANGAR_MCP_TOKEN`/`HANGAR_MCP_TOKEN_FILE` variables.

## Revoke

On **Providers → Agent access**, click **Revoke**, then **Confirm revoke**. The agent's next
request to `/mcp` is refused with HTTP 401 `invalid_token`; nothing is cached, so no session
outlives the revocation. Tokens also stop
working when any of these happens:

- they expire;
- the access mode changes from the one they were issued under;
- their issuer is no longer allowed: removed from `HANGAR_FORWARD_AUTH_ALLOWED_USER`, or no
  longer admitted by the OIDC allowlist.

## Service token for an MCP front end

An agent token is per agent: an operator issues it, it expires, and it names its connections.
Some deployments put a single MCP front end or other trusted service in front of Hangar — a
gateway that already decides who may call which MCP server — and want it to reach `/mcp` with one
bearer secret. For that, the host operator can set **one** long-lived, read-only service token:

```bash
HANGAR_AGENT_SERVICE_TOKEN="$(openssl rand -hex 32)"   # deploy/.env, then restart
```

It is for third-party front ends only: Hangar's own `hangar-fix` client accepts only issued
agent tokens (`hgr_at_…`), not the service token.

The front end sends it as `Authorization: Bearer <token>` to `https://<your-hangar>/mcp` (or
`/api/v1/agent/`). Hangar does not know or care which front end that is; who may reach the
front end, and through which route, is that front end's own business.

| | Agent token | Service token |
|---|---|---|
| Who creates it | an operator, on Providers → Agent access | the host operator, in the environment |
| Where it is accepted | `/mcp` and `/api/v1/agent/` only | the same, and nothing else |
| Agent access switched off, or locked off | refused, 403 `agent_access_disabled` (suspended) | the same |
| forward-auth | must arrive through the trusted proxy (`HANGAR_TRUSTED_PROXY_CIDR` / `X-Hangar-Proxy-Secret`); a forwarded identity other than the allowed operator is refused (`untrusted_peer` / `identity_mismatch`) | the same rules, in the same check, before the token is looked at |
| oidc / disabled | the bearer token is the credential; session cookies are ignored | the same |
| Scopes | `findings:read`, optionally `verify`, optionally `fix:pr` | `findings:read`; `verify` only when its scope allows it (`HANGAR_AGENT_SERVICE_TOKEN_VERIFY=true` until an operator stores a scope); **never `fix:pr`**, even with `HANGAR_AGENT_FIX_PR=true` |
| Connections | the ones named when issued (optionally named repositories) | every connection in Hangar, read on each request (one added later is visible on the next call) — or the connections an operator chose on Providers → Agent access ([scope it](#scope-the-service-token)) |
| Expiry, revocation | expires (≤ 90 days); revocable on the Providers screen; dies with an access-mode change or its issuer leaving the allowlist | none in Hangar: it lasts until the variable is changed or unset and Hangar restarted |
| Shown to the operator | listed, value shown once at issue | only "configured / not configured" and whether it may verify on Providers → Agent access (`service_token_configured`, `service_token_verify` in `GET /api/v1/access/agent-access`); never the value |
| Rate limit | 120 requests per minute per token | `HANGAR_AGENT_PLATFORM_RATE_LIMIT` (default 600) requests per minute for the service token as a whole, shared by everyone behind it |
| Verifications | per repository: one in flight, 60 s cooldown after each (shared by all issued tokens) | only when its scope allows verify; at most `HANGAR_AGENT_SERVICE_TOKEN_VERIFY_BUDGET` (default 10) per 10 minutes across all repositories; one in flight per repository (shared); its own verifications cool a repository down only for itself, while an issued token's cool it down for the service token too |
| Audit / logs | actor `agent:<token id>` | actor `agent:service-token`; `whoami` answers `token_id: "service-token"`, `expires_at: null` |

**"Read-only" means it cannot change anything on the provider** — no pull request, push,
setting or file. It does not mean it causes no provider traffic: with
`HANGAR_AGENT_SERVICE_TOKEN_VERIFY=true` each `hangar_verify_fix` call makes a fresh provider
read of one repository and writes the result as that repository's stored evaluation (the one the
UI shows), exactly as an issued token's verification does. That is why verify is off by default
for the service token, which reaches every connection, and bounded when on.

What it can never do: open a pull request, change anything on a provider or in Hangar's
settings, or reach any route other than the two agent paths — so it cannot issue or revoke tokens, read the token list, or switch
agent access (those routes are behind the operator boundary, where a bearer token is not a
credential at all). A bearer that is neither the service token nor a valid agent token gets the
usual 401 `invalid_token`.

**Strength and handling.** Hangar refuses to start if the value is shorter than 32 characters,
contains a space, control or non-ASCII character (it travels in an HTTP header), has fewer than
10 different characters (a repeated or patterned value is guessable whatever its length), starts
with `hgr_` or has the shape of an issued agent token (a pasted agent token would outlive its
own revocation and expiry and gain every connection — generate a new random value instead, e.g.
`openssl rand -hex 32`), or equals
`HANGAR_SECRET_KEY`, `HANGAR_SECRET_KEY_PREVIOUS`, `HANGAR_SESSION_SECRET`,
`HANGAR_TRUSTED_PROXY_SECRET`, `HANGAR_OIDC_CLIENT_SECRET`, `HANGAR_WEBHOOK_SECRET` or
`HANGAR_POSTGRES_PASSWORD`; the refusal names the variables, never the value. An empty value
means unset. It is compared in constant time and redacted from every log line. While it is set
and agent access is on, the access posture carries an `agent-service-token` warning.
Guessing is bounded: after 30 failed bearer authentications in a minute from one client
address, `/mcp` and `/api/v1/agent/` answer that address 429 `rate_limited` (with `Retry-After`)
for the rest of the minute without checking any token — a valid token included. Successful
requests never count, and no other route is affected.

**Client address behind a proxy.** The address is the connection's peer, unless that peer is
listed in `HANGAR_FORWARDED_ALLOW_IPS` (default `127.0.0.1`), in which case it is the client the
peer names in `X-Forwarded-For`. Behind a reverse proxy on another address — Traefik, Caddy or
nginx in its own container, and every forward-auth deployment — set it to the proxy's address or
network. Otherwise every client arrives with the proxy's address and shares one budget: anyone
who can reach the proxy can lock every agent user out for a minute with 30 bad bearers. That is
the trade-off of a per-address bound, and it remains for clients that genuinely share an address
(one NAT, or one MCP gateway making calls for many users): they share a budget. Set `*` only
when Hangar's port is reachable solely through the proxy, because `*` believes the header from
any peer, and a client that reaches Hangar directly could then name a fresh address on each
request and escape the bound. Trust never follows the header: forward-auth's
`HANGAR_TRUSTED_PROXY_CIDR` is checked against the connection's own peer, so listing the proxy
here neither admits a forged identity nor stops the proxy being trusted.

**Rotation.** Put the new value in the environment, restart Hangar, then update the front end:
from the restart on, only the new value is accepted (there is no overlap window). To stop
accepting it, unset the variable and restart, or switch agent access off for an immediate stop
that also suspends every agent token.

**Behind forward-auth**, route the front end's calls to `/mcp` exactly as the agent routes are
described [above](#enable-it): past SSO, through the trusted proxy (or with
`X-Hangar-Proxy-Secret`), with the identity header stripped.

### Scope the service token

On **Providers → Agent access**, under the service-token line, an operator can narrow what the
service token reaches (`PUT /api/v1/access/agent-access/service-token`, behind the operator
boundary like the switch):

- **Connections** — "All connections" (the default: every connection, including ones added
  later) or a chosen list. Removing a chosen connection drops it from the scope, audited, in
  the same step as the removal (and drops it from every unrevoked agent token too). Hangar never
  gives a new connection an id that the scope or any agent token still lists, so a connection
  added later under the same label is never reached by accident.
- **Allow verify** — whether it may call `hangar_verify_fix`. Until a scope is stored,
  `HANGAR_AGENT_SERVICE_TOKEN_VERIFY` decides; once stored, the stored choice wins — unless the
  host operator set `HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED=true`, which makes the variable
  final (the screen shows the lock, and a different verify is refused with 409
  `service_token_verify_locked`; the connections can still be scoped). The verify
  budget and per-repository bounds above apply either way. It can never be given `fix:pr`.

The scope is one stored setting, read on every agent request, so a change applies on the next
call without a restart. The narrowing is applied exactly as an issued token's connection list
is: `whoami`, `hangar_resolve_repo`, findings, fix plans and verifications all answer as if the
other connections did not exist (`repo_not_found`, never an existence oracle), and `tools/list`
drops `hangar_verify_fix` when verify is not allowed. Each change writes one audit entry
("Service token scope changed"); storing the scope already stored writes nothing. If the stored
value cannot be read, the service token reaches **no** connection and may not verify until an
operator stores a scope again (fail closed; the environment default is not consulted).

## Behind an authenticating platform (`HANGAR_AGENT_AUTH=platform`)

Some deployments run Hangar behind a platform that already authenticates every caller and
decides who may use which tool — an MCP gateway or an identity-aware proxy (for example an
internal developer platform). There, Hangar issuing its own per-agent tokens is a second,
competing identity system. Set:

```bash
HANGAR_AGENT_AUTH=platform
HANGAR_AGENT_SERVICE_TOKEN="$(openssl rand -hex 32)"   # the platform sends this one secret
HANGAR_AGENT_PLATFORM_PEERS=10.20.0.0/24               # the platform's address(es)/network(s), or: local
# HANGAR_AGENT_PLATFORM_HOST_CHECK=self                 # the default: Host must be this container's own IP
```

A platform that joins the app's own Docker network and sends `Host: <container ip>:<port>`
without forwarding headers — such as an MCP gateway attached after consent, at an address that
is not fixed — needs only `HANGAR_AGENT_PLATFORM_PEERS=local` and the default Host check. A
public ingress on the same network (Traefik, for example) is inside `local` too, but it sends
the public hostname and adds `X-Forwarded-For`, so each of rules 2 and 3 refuses it.

In platform mode:

- **Hangar issues no agent tokens.** The issue form is gone from Providers → Agent access, and
  `POST /api/v1/access/agent-tokens` answers 409 with `detail.code`
  `agent_tokens_platform_managed`.
- **Only the service token authenticates** on `/mcp` and `/api/v1/agent/`. Any other bearer — a
  token Hangar issued earlier included, valid or not — is refused before any token is looked
  up, with the same 401 `invalid_token` body as an unknown token (no oracle for which tokens
  exist).
- **Tokens issued earlier are suspended, not deleted.** The list shows them as suspended
  (`suspended_reason: platform_managed`) with **Revoke**, so they can be cleaned up. Setting
  `HANGAR_AGENT_AUTH=tokens` again brings back the ones that are still unrevoked and unexpired.
- **The agent paths answer only the platform.** A request to `/mcp` or `/api/v1/agent/` (or
  `/mcp/`, which Hangar would otherwise redirect to `/mcp`) that is not the platform's is
  handled **exactly as a request for a path Hangar does not have**: Hangar routes it to a path
  no route serves, of the same shape (`/api/v1/<unknown>` for the agent API, `/<unknown>` for
  `/mcp`), and answers whatever that gets on this install — forward-auth's 403 from a peer that
  is not the proxy, OIDC's 401 without a session, the UI's `index.html` (GET) or 405 (POST)
  when the SPA is served, otherwise `404 {"detail":"Not Found"}`. Same status, body and
  headers, byte for byte. That happens before anything on the agent branch: no token is
  compared, the agent-access switch is not read, nothing counts toward the failed-authentication
  throttle. It is logged as an unknown path would be, plus one `debug` line naming the reason.
  An outsider cannot tell the paths exist, whether the channel is on, or whether a bearer was
  right — and cannot spend the platform's budgets. Everything else in Hangar (the UI,
  `/api/v1/access/…`, webhooks) is unchanged. "Not the platform's" is any of the three rules
  below.
- **1. The direct peer must be in `HANGAR_AGENT_PLATFORM_PEERS`** — the address of the TCP
  connection Hangar accepted, never `X-Forwarded-For`. The value is a comma-separated list of
  IP addresses and CIDR networks (host bits clear), and/or the word **`local`**: the networks
  of this container's own non-loopback interfaces (IPv6 link-local left out), **minus the
  gateways this container routes through**, read once at startup and logged at `info`
  (`agent.platform_network`: the CIDRs and the excluded gateways). Each network is the one
  an interface address is configured with (its own prefix), never a route, so a wider device
  route — a VPN's `AllowedIPs`, a CNI plugin's, `10.0.0.0/8 dev eth1` — does not widen
  `local`. `local` suits a platform that joins the app's own network but whose address is not
  fixed. **`local` includes every other container on those networks** — a reverse proxy
  attached to the same network among them; rules 2 and 3 are what keep an honest relaying
  proxy out. The gateway is left out because on a Docker bridge it is the host: a published
  port (the shipped Compose file publishes `127.0.0.1:8000:8000`) is forwarded by
  `docker-proxy` from the gateway's address, so every process on the host would otherwise
  arrive as a `local` peer and write its own Host. **Only the gateways in this container's
  routing table are known:** if your runtime's port forwarder connects from another address
  on an attached network (a second network's gateway, a forwarder of its own), `local` plus a
  published port still admits host-local clients. Then don't publish the port, or name the
  platform's network or address explicitly instead of `local`. An IPv4-mapped entry
  (`::ffff:10.20.0.7`) is read as the IPv4 address it maps.
- **2. No proxy-forwarding headers.** A request carrying any of `X-Forwarded-For`,
  `X-Forwarded-Host`, `X-Forwarded-Proto`, `X-Forwarded-Port`, `X-Forwarded-Prefix`,
  `X-Forwarded-Server`, `Forwarded`, `X-Real-IP`, `Via`, `CF-Connecting-IP`, `True-Client-IP`,
  `X-Client-IP`, `X-Cluster-Client-IP` or `Fastly-Client-IP` is refused, even from a platform
  peer: the reverse proxy that serves Hangar's UI to the public often sits on the same network
  as the platform, and most proxies announce a relay with one of these. **Best effort:** a
  proxy can be configured to add none, which is what rule 3 is for. If your platform adds such
  headers itself, set `HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED=true`. Even then they are refused
  from a peer that is also in `HANGAR_FORWARDED_ALLOW_IPS` or `HANGAR_TRUSTED_PROXY_CIDR` — the
  settings that tell Hangar which machine is the reverse proxy
  (`HANGAR_FORWARDED_ALLOW_IPS=*` therefore refuses them from everyone).
- **3. The Host header must be one of this container's own IP addresses**
  (`HANGAR_AGENT_PLATFORM_HOST_CHECK=self`, the default): an IP literal, optionally with a
  port (`172.18.0.5:8000`, `[fd00::5]:8000`), equal to an address of the container's own
  non-loopback interfaces. A platform that addresses the container directly sends exactly
  that. **Host is written by the client**, though: a reverse proxy relaying a request usually
  passes on the client's own Host (Traefik, Caddy, and nginx with
  `proxy_set_header Host $host` all do), and the only thing constraining it is the proxy's own
  host-based routing — behind a catch-all or default virtual host the client chooses it, an IP
  literal included. So this rule is defence in depth against honest relays, not a barrier
  against a client that can reach the container directly; rule 1 is that barrier. Because a
  request refused here already passed rule 1, it is most likely the platform addressing
  Hangar by name, so the refusal is logged at `info` (`agent.platform_host_refused`, at most
  once a minute, with the peer and the refused Host, sanitized and truncated, and a pointer
  to this setting); every other refusal stays at `debug`. Set
  `HANGAR_AGENT_PLATFORM_HOST_CHECK=off` if your platform sends a hostname.
- **Startup refuses** platform mode without `HANGAR_AGENT_SERVICE_TOKEN` or without
  `HANGAR_AGENT_PLATFORM_PEERS`, and any value of `HANGAR_AGENT_AUTH` other than `tokens` or
  `platform` (gates G27, G28). In either mode G28 also refuses, in `HANGAR_AGENT_PLATFORM_PEERS`,
  `*`, anything malformed, and anything that covers every address — `0.0.0.0/0`, `::/0`, pieces
  that add up to them (`0.0.0.0/1,128.0.0.0/1`), or an IPv6 network holding all of
  `::ffff:0:0/96` (every IPv4 address, as a dual-stack socket reports it); a `local` that
  cannot be resolved (no rtnetlink or `/proc`, i.e. not Linux, or a routing table it cannot
  parse) or resolves to no network; and a
  `HANGAR_AGENT_PLATFORM_HOST_CHECK` other than `self` or `off`. In platform mode the Host
  check also needs the container's own addresses to be readable. In `tokens` mode none of
  these settings has any effect.
- **uvicorn's own proxy-header handling must be off.** The launcher (`python -m hangar`, the
  image's command) sets `proxy_headers=False`; with it on, uvicorn would replace the
  connection's address with `X-Forwarded-For` before Hangar sees it, and rule 1 would read a
  client-written value. If you start `hangar.main:app` with your own uvicorn command, pass
  `--no-proxy-headers`.
- **Behind forward-auth** the platform's requests must still pass the proxy trust, exactly as
  before: send `X-Hangar-Proxy-Secret` (`HANGAR_TRUSTED_PROXY_SECRET`) from the platform —
  the simplest — or have its address in `HANGAR_TRUSTED_PROXY_CIDR` (then it may not also send
  forwarding headers, see above). Do not route `/mcp` or `/api/v1/agent/` through the public
  reverse proxy at all: the platform connects to Hangar directly.
- The agent-access switch and the [service token's scope](#scope-the-service-token) still
  apply: the switch turns the channel off for the platform too, and the scope bounds what the
  platform can reach through Hangar. Per-user decisions (who may call which tool) are the
  platform's.

**Throttling is the platform's job.** Behind the platform every agent arrives as the one service
token, so Hangar cannot tell users apart and its budgets bound the platform as a whole:

| Budget | Default | Setting |
|---|---|---|
| Requests to `/mcp` and `/api/v1/agent/` by the service token (all of its callers together) | 600 per minute (1–10000) | `HANGAR_AGENT_PLATFORM_RATE_LIMIT` |
| Verifications by the service token, across all repositories | 10 per 10 minutes (1–200) | `HANGAR_AGENT_SERVICE_TOKEN_VERIFY_BUDGET` |
| Per-repository verification cooldown for the service token | 60 s, shared by all its callers | — |

Both settings apply to the service token in either mode. Limit each user in the platform; set
these to what the platform as a whole may spend. The failed-authentication bound (30 refused
bearers per minute per client address, then 429 for that address) can no longer be spent by
anyone else: a request from outside `HANGAR_AGENT_PLATFORM_PEERS`, relayed with forwarding
headers or naming another Host, is refused before it counts, so only the platform's own bad bearers do.

**Consequence:** Hangar's own `/mcp` URL is not an endpoint anyone else can use — the Agent
access screen does not show it in this mode and says instead that the agent paths are
reachable only from the platform's network. All agent access goes through the platform. Keep
the service token where only the platform can read it. The access posture carries an
`agent-auth-platform` warning in this mode, whether agent access is on or off.

## How verification stays honest

- A recorded remediation, an open PR, or a "Mark merged" click is **not** a pass.
  `hangar_verify_fix` reads the provider again and evaluates the fresh snapshot **without**
  the remediation overlay. A check counts as `verified_pass` only if that read says so.
- The outcome is `verified` only when every requested check is `verified_pass`. If any check
  still fails, the outcome is `not_verified`. Anything else is `inconclusive`: unknowns, no
  fresh snapshot, or an `expected_revision` the read does not confirm.
- **Revisions.** The GitHub and Gitea adapters record the default-branch head commit each read
  evaluated, and every file read of that interrogation is pinned to it
  ([#222](https://github.com/get2knowio/hangar/issues/222)). `hangar_list_findings` and
  `hangar_get_fix_plan` return it as `observed_revision`. Pass `expected_revision` (a commit
  SHA, 7 to 64 hex characters) to `hangar_verify_fix` and `revision.status` says:
  - `confirmed` — the read evaluated that commit; the outcome follows the checks.
  - `mismatch` — the read evaluated a different commit (yours is not merged yet, or newer
    commits landed). The outcome is `inconclusive` with `error_code: revision_mismatch`,
    never a pass, even if every check passes.
  - `unconfirmed` — the read could not name the commit it evaluated (an empty repository, an
    unreadable branch, a demo connection) or `expected_revision` is not a SHA. An all-pass
    outcome is downgraded to `inconclusive` with `error_code: revision_unconfirmed`.

  `observed_revision` is `null`, with `observed_revision_unavailable_reason`, when it is not
  known: `provider_does_not_report_revision` (demo connections), `revision_not_observed`
  (the last read could not determine the head, or the snapshot predates revision tracking),
  or `revision_superseded` (a webhook changed a determination after the last full read; the
  next read records the revision again). Settings, alerts and CI are repository state at the
  time of the read, not properties of a commit.
- **Checks that do not apply** (spec 018). A check whose applicability rule does not hold for
  the repository, or that an operator marked not applicable, is listed by
  `hangar_list_findings` with `status: not_applicable` and its `applicability` (decision,
  source, evidence, rule, override). It is in neither side of the score, is never a pass, has
  no fix plan (`hangar_get_fix_plan` hands off to the operator, and an agent fix PR is refused
  `not_fixable`; a plan issued before an operator's override is refused `stale_evaluation`
  first, since an override changes the `evaluation_id`), and `hangar_verify_fix` reports its verdict as `not_applicable` — the outcome
  is then never `verified`. Applicability overrides are operator-only: no agent token reaches
  `/api/v1/applicability/overrides`.
- On demo connections the read is simulated, and every response says `simulated: true`.
- If the provider is down or times out, the verification fails and the cached snapshot is
  left untouched. A live connection without a usable credential is never read anonymously.
- If the provider refuses the connection's credential itself (expired, revoked or
  uninstalled), the verification fails with `error_code: credential_rejected`, nothing is
  verified, and the connection is marked `rejected` exactly as a sync would mark it. The
  operator has to replace the credential or reconnect. `GET /api/v1/agent/whoami` reports each
  in-scope connection's `credential_status` (`ok`, `rejected`, `missing`, `unreadable` or
  `demo`) and, when rejected, `credential_rejected_at` — never the credential or the
  provider's error.

## Limits

| Limit | Value |
|---|---|
| Agent requests per token | 120 per minute, `/mcp` and `/api/v1/agent/` together (429 `rate_limited`, `Retry-After`) |
| Verifications per repository | one in flight (409); one completed read per 60 s (429). Failures that never reached the provider are exempt. A service-token verification starts the 60 s cooldown only for the service token. |
| Verifications in flight, whole instance | 4, whoever asks (429 `rate_limited`, `Retry-After: 5`) |
| Service-token verifications | only with `HANGAR_AGENT_SERVICE_TOKEN_VERIFY=true`; 10 per 10 minutes across all repositories (429 `rate_limited`, `Retry-After`) |
| Failed bearer authentication, agent paths | 30 per minute per client address (the `X-Forwarded-For` client when the peer is in `HANGAR_FORWARDED_ALLOW_IPS`); then 429 `rate_limited` with `Retry-After`, before any token is checked |
| Provider read during verification | 60 s timeout, no automatic retry. A row left pending for 180 s is reported `failed`/`abandoned`. |
| `/mcp` request body | 64 KiB (413); one JSON-RPC message per request (a batch is refused) |
| `/mcp` tool result | 256 KiB of structured content (`response_too_large`, never truncated) |
| `hangar-fix` → Hangar | 30 s timeout, no retries, no redirects, responses capped at 256 KiB |
| Findings page | 1–100 (default 50). Cursors are bound to one evaluation; a stale cursor gets 409. |
| Check ids per verification | 32 |

## Threat model (summary)

- **The service token is the one exception to "issued, scoped, expiring".** It is set by the
  host operator, holds only `findings:read` over every connection (plus `verify` if
  `HANGAR_AGENT_SERVICE_TOKEN_VERIFY=true`), never `fix:pr`, and is
  governed by the same switch and proxy checks; see
  [Service token for an MCP front end](#service-token-for-an-mcp-front-end). Treat it like
  any other host secret: whoever holds it can read every connection's findings over MCP.
- **The token is a bearer credential.** It is 256 bits of randomness with a recognisable
  `hgr_at_` prefix, so secret scanners can find a leaked one. Hangar stores only its SHA-256
  digest and compares in constant time. It accepts the token only at `/mcp` and under
  `/api/v1/agent/`, never on UI or operator routes, and only from the `Authorization` header.
- **One door.** The token is checked inside the same `ForwardAuthMiddleware` that guards the
  UI and API, before any MCP processing. Forward-auth still requires the trusted proxy. In
  `disabled` mode the token is the only check on the agent paths, and Hangar is
  unauthenticated there anyway. MCP tools call the same services as the REST agent endpoints
  and re-check the token's scope on every call; a tool the token may not use is neither listed
  nor run.
- **Least privilege.** A token is limited to named connections (and optionally named
  repositories) and to `findings:read` (plus `verify` if you allow it). It cannot change
  policy, suppressions, connections or credentials. Without `fix:pr` it cannot open PRs. Repositories
  outside its scope return 404, as if they did not exist. Only a `fix:pr` token can open a pull
  request, and only as described below.
- **Provider credentials stay in Hangar.** The agent never sees them. Verification uses the
  connection's stored credential server-side, under the same bounds as a sync.
- **Repository text is untrusted.** Descriptions and `.hangar.json` suppression reasons are
  returned only in fields named `untrusted_*`. Control characters are stripped, secret-looking
  strings are redacted, and the text is truncated to 300 characters. The tool descriptions and
  server instructions tell the agent to treat that text as data.
- **Remotes are parsed, never fetched.** A remote that contains credentials is refused, and
  the credentials are never echoed back.

## Agent fix PRs (spec 012)

An agent can ask Hangar to open the fix pull request Hangar itself would open for a failing
content check (a missing `SECURITY.md`, `LICENSE`, `CODEOWNERS`, templates, contributing guide,
Dependabot or release-please config, or a missing update cooldown). It is **off by default**.

**Enable it.** Set `HANGAR_AGENT_FIX_PR=true` and restart, with agent access on (see
[Enable it](#enable-it)).
The access posture then carries an `agent-fix-pr` warning. Unsetting it refuses every agent
write on the next request, including from tokens already issued.

**Issue a token.** On **Providers → Agent access**, tick "Allow fix PRs", pick exactly one
connection and list the repositories. Hangar refuses a `fix:pr` token without an explicit
repository list, or with an expiry over 30 days. Only an operator can issue one; an agent
token is never accepted on the issuing endpoint.

**How an agent uses it.**

1. `hangar_get_fix_plan` on a failing content check. For a `fix:pr` token, Hangar reads the
   provider and returns `diff_preview` (the exact unified diff), `proposed_change` (path, base
   branch and commit, review branch, title, side effects) and a `plan_id`, valid for 15 minutes.
2. The agent reviews the diff, then calls `hangar_open_fix_pr` with that `plan_id`.
3. A maintainer reviews and merges the pull request. Then `hangar_verify_fix`.

### What a `plan_id` binds

A `plan_id` is signed with a key that exists only in the running Hangar process. It binds:

- the agent token that asked for it;
- the connection, repository and check;
- the evaluation (`evaluation_id`: every finding, the remediation overlay and recorded PRs);
- the policy version;
- the default-branch commit Hangar's evaluation read (`observed_revision`);
- the exact change: the preview's digest over path, base branch, base commit, review branch
  and file content;
- an expiry 15 minutes out.

Hangar issues one only when the finding is a confirmed failure, its fix is a pull request,
the connection can write, and the commit the provider reports now is the commit Hangar
evaluated. Otherwise `plan_id` is `null` and `plan_id_unavailable_reason` starts with a code:
`scope_required`, `agent_writes_disabled`, `operator_handoff`, `not_failing`,
`read_only_connection`, `revision_unavailable`, `revision_moved`, `content_unsafe`,
`credential_unavailable`, `credential_rejected` (the provider refused the connection's
credential; the connection is marked `rejected`), `provider_unavailable`,
`preview_rate_limited`, `preview_too_large` or `preview_redacted` (the diff quotes control characters or secret-looking text Hangar hid, so
the preview is not exactly what would be written).

### What invalidates it

Expiry; a Hangar restart; another token; another repository or check; any change to the
evaluation, the policy or the evaluated commit; a change to what would be written (the branch
moved, the file changed, a review branch appeared), which Hangar detects by planning again
against the provider at write time; the finding no longer failing or no longer fixable by a PR
here; the token revoked, expired or its issuer no longer admitted; or the switch turned off.

### What the agent can never do

Push to or update the default branch, merge, force-push, delete a branch, change a setting,
open a PR for a check that is not failing, open a second PR for the same check, change policy
or suppressions, or issue or extend a token. The write runs through the same remediation code
as an operator's "Open fix PR" click: a PR from a `hangar/<check>` review branch, reusing an
open PR or an existing review branch.

If the provider refuses the connection's credential itself while the PR is being written,
`hangar_open_fix_pr` fails with `502 credential_rejected`, the attempt is audited as failed,
and the connection is marked `rejected` (as `hangar_verify_fix` and a sync would mark it). Do
not retry until the operator has replaced the credential or reconnected.

### What is audited

Every attempt that reaches the write path writes the normal remediation audit entry, with the
actor `agent:<token id>` (opened, opened from a reused branch, simulated, or failed). Reusing a
PR that is already open writes nothing, as for an operator. Each attempt is also recorded in
`agent_fix_requests` (token, connection, repository, check, status, PR, audit entry). Presenting
the same `plan_id` again returns that recorded result with `replayed: true` and calls nothing.

### Limits

| Limit | Default | Setting |
|---|---|---|
| Attempts per token | 10 per rolling 24 h (max 100) | `HANGAR_AGENT_FIX_PR_PER_TOKEN_DAILY` |
| Agent attempts per repository (per connection), all tokens | 3 per rolling hour (max 20) | `HANGAR_AGENT_FIX_PR_PER_REPO_HOURLY` |
| Previews (provider reads) per token | 30 per 10 minutes | — |
| `plan_id` lifetime | 15 minutes | — |

Over a limit, the call answers 429 `fix_pr_limit` with `retry_after_seconds`. Refusals before
the write path (a stale binding, a missing scope, a limit) do not count.

Hangar runs as one process. A deployment with several workers would hold several signing keys,
and a `plan_id` would then be refused by the workers that did not issue it. It is never
accepted wrongly.
