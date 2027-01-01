# Changelog

All notable changes to Hangar are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and Hangar aims to
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Per-release detail (commits, PRs, and assets) lives on the
[GitHub Releases](https://github.com/get2knowio/hangar/releases) page; this file
is the human-readable summary going forward.

## [Unreleased]

_Changes landing on `main` that have not yet been released._

## [0.5.5] - 2027-01-01

> **Upgrading from 0.5.4 adds no migration.** An install with `HANGAR_AGENT_AUTH=platform` must set
> `HANGAR_AGENT_PLATFORM_PEERS` before upgrading, or Hangar refuses to start (G28), and its platform
> must address Hangar by the container's own IP unless `HANGAR_AGENT_PLATFORM_HOST_CHECK=off`.
> `tokens` mode, the default, needs nothing.
>
> **Versioning note.** This release changes what platform-mode installs must configure, which
> Semantic Versioning would call a minor release (0.6.0). It is numbered 0.5.5 at the owner's request.

### Changed — in platform mode, the agent paths answer only the platform

- **Breaking for `HANGAR_AGENT_AUTH=platform` installs: set `HANGAR_AGENT_PLATFORM_PEERS`**
  (the platform's own IP addresses or CIDR networks, comma-separated, or `local` for the
  networks this container is attached to) before upgrading — Hangar refuses to start in
  platform mode without it (new startup gate G28). And check the Host your platform sends: by
  default (`HANGAR_AGENT_PLATFORM_HOST_CHECK=self`) it must be the container's own IP address;
  set `off` if the platform sends a hostname. `tokens` mode, the default, is unchanged and
  needs nothing.
- **Outsiders get exactly what an unknown path gets.** In platform mode a request to `/mcp` or
  `/api/v1/agent/` (or `/mcp/`) that is not the platform's is routed to a path no route serves,
  of the same shape, so it gets the same status, body and headers as `/api/v1/<unknown>` or
  `/<unknown>` on that install — forward-auth's 403, OIDC's 401, the SPA's `index.html`/405, or
  the router's 404 — even with the valid service token. It is refused before any token is
  compared, before the agent-access switch is read and before the failed-authentication throttle
  counts it, so outsiders can no longer learn that the paths exist or spend the platform's
  budget. "Not the platform's" is any of:
  - a direct peer (the connection itself, never `X-Forwarded-For`) outside
    `HANGAR_AGENT_PLATFORM_PEERS`. `local` is resolved once at startup (Linux: each interface
    address's own prefix over rtnetlink, never a route, so a wider device route cannot widen
    it) and logged at info; it includes every container on those networks, a reverse proxy
    too, but **not their gateways** — on a Docker bridge the gateway is the host, and a
    published port's `docker-proxy` connects from it on behalf of any host process. A
    forwarder that connects from another address still admits host-local clients through a
    published port (documented);
  - a proxy-forwarding header (`X-Forwarded-For`/`-Host`/`-Proto`/`-Port`/`-Prefix`/`-Server`,
    `Forwarded`, `X-Real-IP`, `Via`, `CF-Connecting-IP`, `True-Client-IP`, `X-Client-IP`,
    `X-Cluster-Client-IP`, `Fastly-Client-IP`; best effort), unless
    `HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED=true` — never from a peer that is also in
    `HANGAR_FORWARDED_ALLOW_IPS` or `HANGAR_TRUSTED_PROXY_CIDR`;
  - a Host header that is not one of the container's own IP addresses (new
    `HANGAR_AGENT_PLATFORM_HOST_CHECK`, default `self`). Host is client-written, so this is
    defence in depth against honest relays (a proxy passing the public hostname), not against
    a client choosing its own Host. A refusal here is logged at info, at most once a minute,
    with the peer and the refused Host, so a platform addressing Hangar by name is
    diagnosable; outsider refusals stay at debug.
- **G28** refuses, in any mode, `*`, a malformed entry, and anything covering every address —
  including pieces that collapse to it (`0.0.0.0/1,128.0.0.0/1`) and an IPv6 network holding
  all of `::ffff:0:0/96`; IPv4-mapped entries are read as IPv4. It also refuses a `local` that
  cannot be read or names nothing, a Host-check value other than `self`/`off`, and (platform
  mode) a Host check when the container's own addresses cannot be read.
- **Providers → Agent access no longer shows Hangar's MCP URL in platform mode.** It says instead
  that the agent paths are reachable only from the platform's network and that agents connect
  through the platform. `GET /api/v1/access/agent-access` adds `platform_peers_configured` (never
  the addresses). The `agent-auth-platform` posture warning describes the new rules.

### Added — brand identity

- **A wordmark, a monogram and a palette** under [`docs/brand/`](docs/brand/README.md) —
  "Vintage aviation meets modern engineering.": the serif "HANGAR" wordmark (with transparent and
  ivory cuts), the serif-H "fleet monogram" app icon as hand-drawn SVG plus a 16-px redraw and
  PNG renders, and the seven-colour palette — Deep ink `#173039`, Ivory `#F7F6F1`, Muted brass
  `#B48A50`, Night flight `#101F25`, Horizon teal `#3A8E7E`, Slate blue `#627E96`, Warm stone
  `#C4BDB0` — with WCAG contrast results, derived text shades and usage rules.
- **The app wears it.** The monogram is the favicon (SVG, PNG fallbacks, Apple touch icon) and,
  with the wordmark, the lockup on a Deep-ink top bar and on the sign-in screen, replacing the
  placeholder glyphs; the browser `theme-color` is Deep ink. The light theme sits on Ivory with
  ink text and warm-stone borders; the dark theme on Night flight with ivory text. Passing status
  is Horizon teal and warning status Muted brass, each through a shade measured to 4.5:1 on every
  surface it appears on. Brass is otherwise an accent: the keyboard focus ring on the top bar and
  in the dark theme, and a rule on the active navigation item. Layouts are unchanged.

### Docs — 0.5.4 is the newest release

- The README, SECURITY.md, the operator guide, the configuration reference, known limitations,
  upgrade and rollback, and image verification name 0.5.4
  (`ghcr.io/get2knowio/hangar:0.5.4@sha256:3235d2e25fc6972c51ec8eb9e8a26b73ea684c30a9531f869f87fdcb71b2655c`)
  as the newest release, with `latest`, `0` and `0.5` on it, `0.5.3`, `0.5.2`, `0.5.1` and `0.5.0`
  on their own digests, `0.4` on 0.4.0 and `0.3` on 0.3.11. The README and the operator guide say
  that upgrading from 0.5.3 is a drop-in (no migration; the head stays `a7d3e9b1c5f2`), that
  `HANGAR_AGENT_AUTH` defaults to `tokens` so an install that does not set it behaves as before,
  and that 0.3.11, 0.4.0, 0.5.0, 0.5.1 and 0.5.2 can go straight to 0.5.4. The brand identity
  above is not in 0.5.4.
- The release ledger records candidate `cand-2026-12-31` (v0.5.4, `8ec6fd1`; `main` one commit
  ahead) and re-observes the evidence the v0.5.4 release run produced. `REL-SIGNATURE` and
  `REL-PROVENANCE` stay verified, now at v0.5.4: on the owner's Mac, with no registry login,
  `cosign verify` (identity `release.yml` at `refs/tags/v0.5.4`) passed on the index digest, the
  same digest against the v0.5.3 identity was refused (negative control), and
  `gh attestation verify` (without `--bundle-from-oci`, so through GitHub's attestation API)
  passed naming `release.yml` at `refs/tags/v0.5.4` and commit `8ec6fd1`. An upgrade of the
  owner's homelab from 0.5.3 to 0.5.4 (the 0.5.4 digest above, `HANGAR_AGENT_AUTH=platform`) is
  recorded as packaged evidence on `OPS-UPGRADE` and `AGENT-TOKEN-BOUNDARY`; it verifies
  neither.

## [0.5.4] - 2026-12-31

> Upgrading from 0.5.3 adds no migration. `HANGAR_AGENT_AUTH` defaults to `tokens`, so an instance that does not set it behaves as before.

### Added — platform-managed agent auth, and a scoped service token

- **`HANGAR_AGENT_AUTH=platform`** for a Hangar that runs behind an authenticating platform (an
  MCP gateway or identity-aware proxy) that owns agent identity and access. Hangar then issues no
  agent tokens (`POST /api/v1/access/agent-tokens` answers 409 `agent_tokens_platform_managed`),
  and `/mcp` and `/api/v1/agent/` accept only `HANGAR_AGENT_SERVICE_TOKEN`: any other bearer, a
  token Hangar issued earlier included, gets the same 401 as an unknown token. Tokens issued
  earlier stay listed as suspended ("platform-managed") and can still be revoked. Startup refuses
  platform mode without `HANGAR_AGENT_SERVICE_TOKEN`, and any value other than `tokens` or
  `platform` (gate G27). In practice all agent access then goes through the platform, since a
  direct client needs its secret. The default, `tokens`, is today's behaviour.
- **Scope the service token** on Providers → Agent access (`PUT
  /api/v1/access/agent-access/service-token`): all connections or a chosen list, and whether it
  may verify (`HANGAR_AGENT_SERVICE_TOKEN_VERIFY` is now only the default until a scope is
  stored). Never `fix:pr`. Applied on the next request through the same connection narrowing as
  an issued token, audited, and fail-closed on an unreadable stored value.
- **Upgrade note on verify:** an install that stores nothing keeps today's behaviour
  (`HANGAR_AGENT_SERVICE_TOKEN_VERIFY` decides). Once an operator saves a scope on the Providers
  screen, the stored verify choice wins over the variable, in both directions. A host operator
  who wants the variable to stay final sets `HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED=true`:
  Hangar then ignores a stored verify choice and refuses to change it (409
  `service_token_verify_locked`).
- **Removing a connection drops it from agent credentials.** Its id is removed from the service
  token's scope and from every unrevoked agent token in the same transaction, with an audit
  entry each, and a new connection is never given an id that a scope or any agent token still
  lists. Before this, a connection re-added under the same label could get the old id and be
  reached by a credential that was never granted it.
- **Service-token budgets:** `HANGAR_AGENT_PLATFORM_RATE_LIMIT` (requests per minute for the
  service token, default 600; an issued token keeps 120) and
  `HANGAR_AGENT_SERVICE_TOKEN_VERIFY_BUDGET` (verifications per 10 minutes, default 10). Behind a
  platform every user shares them, so per-user throttling is the platform's job; give the
  platform an address of its own via `HANGAR_FORWARDED_ALLOW_IPS`.
- The service token is now compared as SHA-256 digests, so the comparison time does not depend
  on the configured value's length.
- In platform mode the Agent access screen shows only the switch, the endpoint, the service
  token's scope and any earlier tokens (to revoke); the access posture gains an
  `agent-auth-platform` warning (shown whether agent access is on or off).

### Fixed — the agent-access switch no longer looks disabled

Clicking **Agent access (MCP)** on Providers → Agent access opens a confirmation, and nothing changes until
**Turn on** or **Turn off** is clicked. The box used to stay as it was meanwhile, so it looked disabled. It now
shows the state being asked for, with "Pending — confirm below" beside it; clicking it again or **Cancel**
backs out, and nothing is stored until the confirmation.

### Docs — 0.5.3 is the newest release

- The README, SECURITY.md, the operator guide, the configuration reference, known limitations,
  upgrade and rollback, and image verification name 0.5.3
  (`ghcr.io/get2knowio/hangar:0.5.3@sha256:d73691929f500209f2a14289af43c299eee0cef656c9fda5250dd510d6394cbc`)
  as the newest release, with `latest`, `0` and `0.5` on it, `0.5.2`, `0.5.1` and `0.5.0` on their
  own digests, `0.4` on 0.4.0 and `0.3` on 0.3.11. The README and the operator guide say that
  upgrading from 0.5.2 or 0.5.1 is no longer a drop-in (migration `a7d3e9b1c5f2`, with its
  pre-migration backup, and no score-history entry), name the agent-access switch and
  `HANGAR_FORWARDED_ALLOW_IPS` as what to read first, and say that 0.3.11, 0.4.0 and 0.5.0 can go
  straight to 0.5.3. Upgrade and rollback names `a7d3e9b1c5f2` as the packaged head.
- The release ledger records candidate `cand-2026-12-28` (v0.5.3, `b2e0054`) and re-observes the
  evidence the v0.5.3 release run produced. `REL-SIGNATURE` and `REL-PROVENANCE` stay verified,
  now at v0.5.3: on the owner's Mac, with no registry login, `cosign verify` (identity
  `release.yml` at `refs/tags/v0.5.3`) passed, the same digest against the v0.5.2 identity was
  rejected (negative control), and `gh attestation verify` passed naming `release.yml` at
  `refs/tags/v0.5.3` and commit `b2e0054`. An upgrade of the owner's homelab from 0.5.2 to 0.5.3 (the
  0.5.3 digest above) is recorded as packaged evidence on `OPS-UPGRADE` and
  `AGENT-TOKEN-BOUNDARY`; it verifies neither.

## [0.5.3] - 2026-12-27

> **Versioning note.** This release adds a database migration (`a7d3e9b1c5f2`, an `install_settings`
> table) and two features, which Semantic Versioning would call a minor release (0.6.0). It is
> numbered 0.5.3 to keep the 0.5.x numbering. Upgrading from 0.5.x is no longer migration-free:
> Hangar takes its pre-migration backup and migrates on first start, as for 0.5.1.

### Added — a read-only service token for an MCP front end

- New **`HANGAR_AGENT_SERVICE_TOKEN`** (unset by default): one long-lived bearer secret that an
  MCP front end or other trusted service can use to reach `/mcp` (and `/api/v1/agent/`) without
  an operator-issued token per user. It is accepted exactly where agent tokens are, through the
  same access check (forward-auth still requires the trusted proxy), and only while agent access
  is on — switching agent access off (or locking it off) refuses it with the same
  `agent_access_disabled` answer.
- It is **read-only** — meaning it cannot change anything on a provider: `findings:read` over
  every connection, and never `fix:pr`, even with `HANGAR_AGENT_FIX_PR=true`. It works on no
  other route, so it cannot issue or revoke tokens or switch agent access. Calls are attributed
  to `agent:service-token`. Hangar's own `hangar-fix` client does not use it (it accepts only
  issued `hgr_at_…` tokens).
- **Verify is opt-in** with `HANGAR_AGENT_SERVICE_TOKEN_VERIFY=true` (off by default). A
  verification is not passive: it makes a fresh provider read of one repository and writes the
  result as that repository's stored evaluation. When allowed, the service token may start at
  most 10 verifications per 10 minutes across all repositories, and its verifications start the
  per-repository 60 s cooldown only for itself, so it cannot hold issued tokens' verifications
  back. Instance-wide, at most 4 verifications (any token) now run at once.
- Hangar refuses to start if the value is shorter than 32 characters, contains a space, control
  or non-ASCII character, has fewer than 10 different characters, starts with `hgr_` or has the
  shape of an issued agent token, or equals another Hangar secret; the message says to generate
  a new random value (`openssl rand -hex 32`). It is compared in constant time, redacted from
  logs and never displayed. Rotate it by changing the variable and restarting.
- Failed bearer authentication on `/mcp` and `/api/v1/agent/` is now limited per client address:
  after 30 failures in a minute that address gets 429 with `Retry-After` on those paths for the
  rest of the minute, before any token is checked. Successful requests never count; other routes
  are unaffected. This applies to issued agent tokens too.
- New **`HANGAR_FORWARDED_ALLOW_IPS`** (default `127.0.0.1`; comma-separated IPs/CIDRs, or `*`):
  the peers whose `X-Forwarded-For` / `X-Forwarded-Proto` Hangar believes. The failed-auth limit
  keys on the client those peers name, so behind a reverse proxy in another container set it to
  the proxy's address or network — otherwise every client shares the proxy's budget and one
  client's 30 bad bearers lock all agent users out for a minute. Use `*` only when Hangar is
  reachable solely through the proxy. A malformed value refuses startup (gate G26).
  forward-auth's `HANGAR_TRUSTED_PROXY_CIDR` keeps checking the connection's own peer, never the
  header: `python -m hangar` now turns uvicorn's own proxy-header rewriting off and Hangar
  applies the list itself after recording that peer. Previously a proxy on loopback with a
  `127.0.0.1/32` CIDR had its forwarded requests refused as untrusted, because uvicorn had
  already replaced the peer with the forwarded client. uvicorn's own `FORWARDED_ALLOW_IPS`
  variable no longer has any effect; use `HANGAR_FORWARDED_ALLOW_IPS`.
- Providers → Agent access shows "Service token: configured … / not configured" and whether it
  may request verifications; the agent-access API gains `service_token_configured` and
  `service_token_verify`, the access posture an
  `agent-service-token` warning while it is accepted, and `whoami`'s `expires_at` is `null` for
  the service token (it has no expiry). The posture contract now also lists the existing
  `agent-access-invalid` warning code.

### Fixed — the connection menu closes when you click elsewhere

- The topbar connection switcher's menu now closes on a click anywhere outside it, or on
  Escape. Before, only clicking *All connections* again closed it (owner report on 0.5.2).

### Added — switch agent access (MCP) on and off from inside Hangar

- **Providers → Agent access** now has an **Agent access (MCP)** switch. Until now the agent
  channel could only be opened with `HANGAR_AGENT_ACCESS`, which some installers fix at install
  time and never let you change. An operator can now turn the channel on or off from Hangar,
  after a confirmation that says what turning it on allows (agents can read findings, fix plans
  and verification results with a scoped, expiring, revocable token; pull requests only if
  `HANGAR_AGENT_FIX_PR` is on) and shows the endpoint URL. It takes effect on the next agent
  request, with no restart. Each change is recorded in the audit log with who made it.
- `HANGAR_AGENT_ACCESS` is now the **default**, not the only switch: an install where nobody
  has used the switch behaves exactly as before. Once switched in Hangar, the stored choice wins
  and survives restarts; the screen says whether the state comes from Hangar (when, and by whom)
  or from `HANGAR_AGENT_ACCESS`.
- **Behaviour change — once a choice is stored, unsetting `HANGAR_AGENT_ACCESS` no longer
  closes the channel.** Only the switch (or `HANGAR_AGENT_ACCESS_LOCKED`) does; check
  Providers → Agent access before relying on the variable. While the state still follows the
  variable, **Pin on** / **Pin off** stores it explicitly (audited as a pin) so a later change of
  the variable cannot move it. A stored choice that is unreadable refuses the channel (fail
  closed, shown as such, with an `agent-access-invalid` posture warning) instead of falling
  back to the variable. Removing the lock brings a stored choice back; startup warns while
  the lock hides a stored choice that disagrees with it.
- Two operators making the first choice at the same moment no longer get an error; one choice
  is stored and audited once.
- In forward-auth mode an agent request from a peer that is not the trusted proxy is refused
  before any database read (same `untrusted_peer` / `identity_mismatch` answers as before).
- **Turning it off** refuses every agent request at once (`/mcp` and `/api/v1/agent/` answer
  403 `agent_access_disabled`) and closes token issuance. Existing tokens are **suspended, not
  deleted** — listed as `suspended`, and honoured again if the channel is turned back on.
- New **`HANGAR_AGENT_ACCESS_LOCKED`** (default `false`) lets a host operator make
  `HANGAR_AGENT_ACCESS` final: the switch then shows "locked by the host operator" and refuses
  changes. With `HANGAR_AGENT_ACCESS=false` it forbids agent access on that host; it never opens
  anything.
- API: `GET`/`PUT /api/v1/access/agent-access` (behind the normal access boundary; an agent
  token is never accepted there). Agent tokens gain a `suspended` field.
- Upgrading adds one empty table (`install_settings`, migration `a7d3e9b1c5f2`); downgrading
  drops it and the install follows `HANGAR_AGENT_ACCESS` again.

### Docs — 0.5.2 is the newest release

- The README, SECURITY.md, the operator guide, the configuration reference, known limitations,
  upgrade and rollback, and image verification name 0.5.2
  (`ghcr.io/get2knowio/hangar:0.5.2@sha256:8a7efda4a5da01b95280500bdce2dafc1591f12168c91e0dab2b147db7f0a4a7`)
  as the newest release, with `latest`, `0` and `0.5` on it, `0.5.1` and `0.5.0` on their own
  digests, `0.4` on 0.4.0 and `0.3` on 0.3.11. The README and the operator guide say that
  upgrading from 0.5.1 is a drop-in (no migration, no backup, no score-history entry) and that
  0.3.11, 0.4.0 and 0.5.0 can go straight to 0.5.2 with the same notes as for 0.5.1.
- The release ledger records candidate `cand-2026-12-26` (v0.5.2, `9e18d1a`) and re-observes
  the evidence the v0.5.2 release run produced. `REL-SIGNATURE` and `REL-PROVENANCE` went back
  to unverified until the check outside CI was run against 0.5.2, and are verified again: on
  2026-12-26, on the owner's Mac with no registry login, `cosign verify` (identity `release.yml`
  at `refs/tags/v0.5.2`) and `gh attestation verify` both passed for the 0.5.2 digest. No negative
  control was reported for 0.5.2.

## [0.5.2] - 2026-12-26

> **Versioning note.** This release adds a way to adopt an existing GitHub App, which Semantic
> Versioning would call a minor release (0.6.0). It is numbered 0.5.2 to match 0.5.1's numbering.

### GitHub App — recover an App that already exists on GitHub

- **Use an existing Hangar App.** A GitHub App outlives Hangar's copy of it: when a database is
  wiped or an install deleted, or the App's last connection is removed, the App stays on GitHub
  with its name taken, and the next install could neither create another nor adopt it. The
  Add-connection dialog now offers *Use an existing Hangar App*. You generate a new private key on
  the App's settings page and give Hangar the App ID and the key. Hangar verifies the key against
  `GET /app`, lists any permission the App lacks for checks or writes, stores it encrypted, and
  continues to GitHub's install page like any reused App (`POST /api/v1/providers/github/app/existing`).
- **Checked before you leave Hangar.** *Connect with GitHub* now shows the name of the App it will
  ask GitHub to create, which you can change, and checks GitHub anonymously
  (`GET /api/v1/providers/github/app/preflight`). If a public App already has that name, or the
  name earlier versions used, Hangar says so and offers the alternatives instead of sending you
  into a refusal. A "not found" is reported as inconclusive, because GitHub hides private Apps.
- **A less collision-prone default name.** The proposed App name is now
  `Hangar (<host>) <suffix>`, where the six-character suffix is stable for the instance and kept
  within GitHub's 34-character limit. It used to be the same `Hangar (<host>)` for every install
  on a hostname.
- The one-click flow refuses to start without a usable `HANGAR_SECRET_KEY`. Before, GitHub would
  create the App and Hangar would then fail to store its key, leaving the App orphaned.
- Removing an App's last connection now says plainly that the App still exists on GitHub until
  you delete it, and that you can reuse it later. `docs/connecting.md` and the operations runbook
  explain both ways out (reuse or delete). A new upgrade test confirms that App registrations
  written by 0.3.11, 0.4.0 and 0.5.0 survive the upgrade and are reused.
- **Hardening from a security review of the above.**
  - The key you hand over is proved by a JWT it signs for that request. githubkit caches App
    JWTs and installation tokens process-wide by App ID alone, so for up to eight minutes after
    a real key was used, *any* well-formed key for the same App would have been accepted and
    stored. Every App client Hangar builds (the existing-App check, the install return, uninstall,
    and connection reads) now caches tokens per signing key, so a replaced key never rides the
    old key's tokens either.
  - A 422 validation error no longer echoes what was submitted (pydantic's `input`/`ctx` carried
    the whole body, private key included); it names the field and the problem only. App-wide.
  - Re-keying an App Hangar holds moves every connection of that App to the new key in the same
    transaction, keeps the stored webhook/client secrets, and only then advises deleting the old
    keys on GitHub. The response lists the re-keyed connections.
  - A held App that no connection uses no longer blocks adopting a different one (it is
    replaced, and named); a held App in use is refused with the connections that use it. *Connect
    with GitHub* forgets an unused App whose key GitHub now refuses (deleted App, revoked key)
    and offers a new one instead of an install page for a dead App. The dialog offers *Use an
    existing Hangar App* even when an App is registered.
  - GitHub hosts are compared in one spelling (lower-case scheme and host, no default port, no
    trailing slash); registrations stored in an older spelling are still found. Only `http(s)`
    hosts without credentials, query or fragment are accepted; an App page link from GitHub is
    shown only when it is on that host. Links the dialog builds from what you type are built from
    the validated host and a slug-shaped App only (CodeQL `js/xss-through-dom`).
  - Odd GitHub answers (a non-JSON 200 on the name check, a slug lookup or `GET /app` without an
    App id) are reported cleanly instead of failing with a server error; `Ivy-app` is a slug, not
    a Client ID, and a Client ID must be the App's own. Concurrent adoptions cannot silently
    overwrite each other (the registration write is conditional). Adoptions, key replacements and
    forgotten Apps are recorded in the audit log, without key material.

### Fixed — connection dots say something true; accepting checks never looks like a no-op

- **Connection status dots are health, not write access.** The topbar switcher's dots used
  to be green for *All connections* (even with none) and on the button always, and yellow on
  a connection that merely had no write grants — explained nowhere. Every connection dot (the
  switcher and the Providers card, which was hardcoded green too) now shows the connection's
  health from its own state: green synced and fresh, yellow stale or partly synced, red sync
  failing or credential refused/missing, grey not synced yet or demo data — with the label
  shown beside it, the reason on hover, and a legend in the switcher. *All connections* has
  no dot when there are no connections and otherwise the colour of the connection worst off,
  naming the ones that need attention. Read-only is said in words ("read-only — Hangar can
  read and score these repos but cannot open fix PRs or change settings"), with a link to
  *Writable connections* in the connecting guide; the Providers access pill is neutral.
  Repo counts are pluralized ("1 repo").
- **Accepting new checks says why a score did not move.** On an install upgraded from 0.3.11
  whose repos had not been synced by the new version, a repo has no score yet (its snapshot
  predates what Hangar now records), so accepting every new check left the dashboard as it was
  and the preview said only "No repo's score changes". The impact preview now names the reason
  for each affected repo whose figure stays put (`RepoImpact.no_change_reason`:
  `awaiting_sync`, `not_counted` — the checks do not apply, `same_figure` — rounds to the same
  percentage, `not_measured`), counts the repos waiting on a sync (`awaiting_sync_count`), and
  after the accept stays open to say so with a **Refresh now** that syncs those connections.
  `ScoreBrief` carries its `unmeasured_reason`. On a repo synced by this version the accept
  moves the dashboard figure exactly as previewed, and a refresh keeps it (pinned by
  regression tests against the real v0.3.11 database, migrations and GitHub detector).
- **A repo-body `304` no longer carries forward from a snapshot that recorded no
  evaluations.** A pre-#204 snapshot (e.g. v0.3.11's) is re-read in full instead of having its
  recorded fails carried and the other body checks called evaluated.

### Docs — 0.5.1 is the newest release

- The README, SECURITY.md, the operator guide, the configuration reference, known limitations,
  upgrade and rollback, and image verification name 0.5.1
  (`ghcr.io/get2knowio/hangar:0.5.1@sha256:1ff0ebd2b95aae85a1fbfffcdb9f52bde52a4bfce2e594d77a13a5022fd490b1`)
  as the newest release, with `latest`, `0` and `0.5` on it, `0.5.0` on its own digest, `0.4`
  on 0.4.0 and `0.3` on 0.3.11. The README and the operator guide say what upgrading from 0.5.0
  changes (migration `c6d2a8e4f1b7`, one score-history entry announcing the rule change,
  secret scanning and dependency review counting on public repositories only, snapshots reading
  *awaiting evaluation* until the next sync) and that 0.3.11 and 0.4.0 can go straight to 0.5.1.
- The release ledger records candidate `cand-2026-12-24` (v0.5.1, `3ffddce`) and re-observes
  the evidence the v0.5.1 release run produced. `REL-SIGNATURE` and `REL-PROVENANCE` are
  verified: outside CI, with no registry login, the owner ran `cosign verify` and
  `gh attestation verify` against the 0.5.1 and 0.5.0 digests and both passed, and 0.5.1's
  digest was rejected against 0.5.0's signing identity.
- The repository controls review records the default `GITHUB_TOKEN` permission (observed
  `write`, still an owner action) and the organization 2FA requirement (observed enabled).

## [0.5.1] - 2026-12-24

> **Versioning note.** This release adds a check and changes which checks apply to private
> repositories, which Semantic Versioning would call a minor release (0.6.0). It is numbered
> 0.5.1 at the owner's request.

### Checks — private vulnerability reporting; paid features count only on public repositories (catalog v3)

- New check `private_vulnerability_reporting` ("Private vulnerability reporting enabled",
  Security, settings tier). GitHub: `GET /repos/{o}/{r}/private-vulnerability-reporting`, which
  needs only repository metadata read — `enabled: true` passes, `false` fails; a 403 is `unknown`
  (missing permission), a 400/410/422 (GitHub's documented error where the feature does not
  exist) `unknown` (unavailable) rather than a failed sync, a 404 or any other answer `unknown`
  (undeterminable). With `write_settings` (administration write) the fix previews the current
  value, turns it on (`PUT`) and reads it back; otherwise it is a deep link to the repository's
  security settings. Gitea: `unknown` (unavailable). It arrives in **catalog version 3** and so
  starts in **preview**: shown, scored nowhere until accepted.
- New repository fact `public`, from the repository body Hangar already reads. `internal`
  counts as not public, and so does a Gitea repository in a private or limited organization
  (when the body carries `owner.visibility`). `secret_scanning` and `dep_review` now apply to
  **public repositories only** — on a private one their feature is a paid add-on (on Gitea,
  which has no paid tier, `dep_review` follows the same rule for consistency) — and
  `private_vulnerability_reporting` exists only on public repositories, so it is not even
  requested on a private one. A private repository is `not_applicable` on all three. Opt one
  into `secret_scanning` or `dep_review` with an *applies* override, under which the check is
  evaluated normally. An override cannot make `private_vulnerability_reporting` apply to a
  private repository: it reads `override_without_subject`. Each rule now declares what an
  override does where it does not apply (`override_effect`: `withhold_vacuous_pass`, spec 018's
  behaviour and the default; `evaluate`; `no_subject`). See [Public vs private
  repositories](docs/scoring.md#public-vs-private-repositories).
- **Scores move for private repositories** that were scored on secret scanning or the
  dependency-review workflow. Migration `c6d2a8e4f1b7` (the new head) writes one install-wide
  score-history entry naming the change on an install that has a policy, as spec 018's did; an
  upgrade from v0.3.11 or v0.4.0 now adds two such entries, one from v0.5.0 adds one. A snapshot
  stored before the upgrade has no `public` fact, so its figure reads *awaiting evaluation* until
  the next sync records it (a fact recorded as undetermined is still a measured `unknown`). Demo
  repositories, which never sync, get the fixture's missing fact — and the new check's simulated
  result — at startup.
- One more conditional read per public repository per poll (the typical shape: 18 requests on a
  first read, 14 on an unchanged repository, still 1 quota-consuming).

### Dependencies — the open Dependabot updates, batched

- Backend: SQLAlchemy 2.1.10 (from 2.0.54; the floor is now `>=2.1.10`) and authlib 1.9.12.
  SQLAlchemy 2.1 types `Select` by its column types rather than a tuple, and its untyped
  `text()` results no longer infer a type, so two type annotations change (a statement helper
  and a migration's count). Runtime code is unchanged; the full backend suite passes on 2.1.
- Frontend: react and react-dom 19.3.1, @types/react 19.3.4, jsdom 31.0.1 (test environment),
  and the dev group (Playwright 1.66.0, Tailwind CSS 4.3.5, @vitejs/plugin-react 6.3.1,
  eslint-plugin-react-refresh 0.5.8, globals 17.15.0, Prettier 3.10.3).
- CI: actions/setup-node v7.2.0, actions/setup-python v7.1.0,
  actions/dependency-review-action v5.0.1 and amannn/action-semantic-pull-request v6.1.4,
  pinned by commit SHA in every workflow that uses them.
- Frontend tests: vitest 5.1.2 (from 4.1.12) and @testing-library/jest-dom 8.0.0, which
  supports only vitest 5 (#291). The test setup now imports `@testing-library/jest-dom/vitest`,
  because vitest 5 no longer reads matcher types from the global `jest.Matchers` that the bare
  entry declares. Vitest 5 also clears mock call history before every test by default; the
  suite already reset its mocks per test, so all 153 tests pass unchanged.
- Not taken: the Python 3.15 base image (#249).

### CI — upgrades are rehearsed from v0.5.0 too (spec 007)

- `deploy/upgrade-starts.json` adds v0.5.0
  (`ghcr.io/get2knowio/hangar@sha256:fa44c1f653421dfbd3b012ad270832b790c1c73b343fb210928f0a93d9902e22`,
  Alembic revision `f3b8d2a6c4e1`) as a third starting release beside v0.3.11 (pre-Alembic) and
  v0.4.0. Every pull request's Image workflow, and the go/no-go rehearsal, now upgrade from each
  of the three to the image under test, on each platform; the go/no-go record requires a passing
  `recovery@v0.5.0` report.
- While the packaged head is still v0.5.0's, the upgrade from it migrates nothing
  (`schema.migrate.current`, no pre-migration backup) and adds no applicability announcement
  row, which only an upgrade crossing spec 018's migration (from v0.3.11 or v0.4.0) writes. Its
  read-only interrupted-migration scenario is recorded `not-applicable`, never a pass; the
  v0.3.11 and v0.4.0 starts gate that fault.
- New hermetic fixture `backend/tests/fixtures/v0_5_0_seeded.sql`, written by the real v0.5.0
  code (`scripts/ops/make_legacy_fixture.py --release v0.5.0`), and tests for the upgrade from
  it. `docs/operations/upgrade-rollback.md` lists all three starts; the note that upgrades from
  v0.5.0 are not rehearsed is gone.

### Docs — 0.5.0 is the newest release

- The README, SECURITY.md, the operator guide, the configuration reference, known limitations,
  upgrade and rollback, and image verification name 0.5.0
  (`ghcr.io/get2knowio/hangar:0.5.0@sha256:fa44c1f653421dfbd3b012ad270832b790c1c73b343fb210928f0a93d9902e22`)
  as the newest release, with `latest`, `0` and `0.5` on it, `0.4` on 0.4.0 and `0.3` on 0.3.11.
  The README says what upgrading from 0.4.0 changes and that 0.3.11 can go straight to 0.5.0.
- The release ledger records candidate `cand-2026-12-23` (v0.5.0, `640bff0`) and re-observes the
  evidence the v0.5.0 release run produced. `REL-PROMOTION-RULE` (the publish succeeded on its
  first attempt) and `REL-KNOWN-GOOD` (0.4.0 is now the previous known-good) are verified.

## [0.5.0] - 2026-12-23

### Added — checks that do not apply to a repository leave its score (spec 018)

- Seven checks now count only where they apply, decided from repository facts each sync
  records: `pinned_deps` (a root Dockerfile), `actions_pinned_sha` and `dangerous_workflow`
  (CI workflows), `release_health` and `signed_releases` (published releases), `lockfile` (a
  root package manifest — see #274 below for the ecosystems) and `two_fa` (an organization owner).
  Elsewhere they are **not applicable**: in neither the numerator nor the denominator, never a
  pass, not remediable. Before, such a check passed vacuously or failed. Every other check is
  unchanged.
- A fact that cannot be read keeps the check applicable and `unknown` (new reason
  `applicability_undetermined`), so lost access never raises a score. The facts come from reads
  the sync already makes: **no new provider requests**.
- Operators can override applicability either way per repo, with a required reason, from Repo
  Detail (*Applicability…*) or the catalog (*Overrides…*), after a dry-run impact preview
  (`/api/v1/applicability/overrides{,/preview,/clear,/clear/preview}`); each change is
  recorded in the score history. Agent tokens cannot reach these endpoints.
- Repo Detail shows not-applicable checks with their evidence and a *Repository facts* panel;
  the breakdown reads `N ÷ D scored · K not applicable`; the catalog and `docs/checks.md` say
  what each check *applies to*. Agents see `status: not_applicable` with the applicability
  evidence, get no fix plan, and `hangar_verify_fix` reports `not_applicable`, never a pass.
- Contract: new `not_applicable` in `Determination`, `FindingStatus`, `BulkExclusionReason`,
  `BulkOutcome`, the verification status and `RemediationError.code` (`409`); new
  `applicability_undetermined` and `override_without_subject` (`UnknownReason`) and
  `none_applicable` (`UnmeasuredReason`);
  `ScoreBreakdown` gains `not_applicable`, `not_applicable_ids`, `applicability_overrides` and
  `preview_not_applicable`; Repo Detail gains `traits` and per-check `applicability`.

- An *applies* override decides that a check counts; it never makes a pass of evidence that was
  not there. Where the repository's facts say the subject is absent (e.g. `pinned_deps` forced
  on a repo with no Dockerfile) the finding is `unknown` with the new reason
  `override_without_subject`; where they could not be read it is `unknown`
  (`applicability_undetermined`, or the detector's own reason). A recorded fail stands.
- The GitHub and Gitea detectors no longer read an unread input as a result: a refused or
  unreadable Dockerfile read leaves `pinned_deps` `unknown` (`missing_permission` /
  `undeterminable`); a refused latest-release read leaves `release_health` and, without other
  evidence, `signed_releases` `unknown` (`missing_permission`), as does a release or head commit
  with no usable date (`undeterminable`); a workflow directory that cannot be listed leaves
  `dep_review`, `conventional` (unless a commitlint config exists), `actions_pinned_sha`,
  `dangerous_workflow`, `ci_tests_on_pr`, `sbom` and `signed_releases` `unknown`
  (`undeterminable`) instead of failing or passing them.
- Concurrent override or acceptance changes on one repository no longer lose each other: the
  row is locked and re-read before its JSON map is rewritten. An override request whose repo is
  removed before its write answers `404 repo_not_found` and writes nothing, instead of reporting
  the impact while skipping it. The agent `evaluation_id` now changes when an override does.
- The catalog's pass bar counts passes out of the repos a check applies to and shows the
  not-applicable count beside it.

#### Upgrade notes

- Demo fixtures are never synced, so on startup a demo-connection repo stored without facts
  gets the fixture's own facts (as a fresh demo seed has); it no longer reads *awaiting the next
  sync* forever. Live connections are untouched.
- Migration `f3b8d2a6c4e1` adds the facts and overrides columns and, on an install with a
  stored policy, writes one install-wide score-history entry ("Applicability rules
  introduced: …") so the score change reads as a rule change. Scores of repositories that
  lacked a Dockerfile, workflows, releases or a manifest **rise** where those checks were
  failing and **fall** where they passed vacuously. Until its next sync each repository shows
  *awaiting the next sync*: nothing is assumed about facts that were never read. Downgrading
  drops the facts and any overrides.

### Fixed — a repository with no CI reports `ci_workflow_green` as a fail, not unknown (#275)

- A repository whose workflow directory holds no workflow and whose default branch has no CI
  result now **fails** `ci_workflow_green` ("Default-branch CI is failing or not configured"),
  with the evidence *No workflows in .github/workflows and no Actions run on the default
  branch* on GitHub, and *No workflows in .gitea/workflows or .github/workflows and no commit
  status on the default branch* on Gitea. Before, it was `unknown` and lowered coverage.
- It stays `unknown` whenever a read could not settle it: the workflow directory or the runs
  (status) could not be read, a run is still in progress, workflows exist but have not run yet,
  or the connection has no file reads. The check still applies to every repository. Both reads
  were already made: **no new provider requests**.

Closes #275.

### Fixed — `lockfile` covers Go, Ruby, PHP and Pipenv repositories (#274)

- `lockfile` now recognises `go.sum`, `Gemfile.lock`, `composer.lock` and `Pipfile.lock`, and the
  `package_manifest` fact that decides whether it applies now also counts a root `go.mod`,
  `Gemfile`, `composer.json` or `Pipfile`. A Go, Ruby, PHP or Pipenv repository was *not
  applicable* for `lockfile` under spec 018; it is now checked: it fails without its lockfile and
  passes with it. Both are read from the tree Hangar already lists: **no new provider requests**.
  One of these lockfiles counts alongside its own manifest (a stray `go.sum` with no `go.mod`
  locks nothing), which also keeps the no-tree fallback to the probes it made before.
  Closes #274.

### Fixed — a fix the provider refuses for the credential marks the connection rejected (#256)

- A remediation preview or write (settings patch or config PR), a bulk plan preview or bulk
  target write, and an agent fix-PR preview or write that GitHub or Gitea answers by refusing
  the connection's credential (401, or a GitHub App that can no longer mint a token) now mark
  the connection `rejected`, as sync and the other reads do: same race guard (a credential
  replaced while the call was in flight is not marked), same `system` audit entry. A preview or
  write the provider accepts clears it; a rate limit, an outage or a 403 on one repository
  changes nothing.
- Each path says so instead of a generic failure, and never reports a fix as written: the
  operator API answers `502` with code `credential_rejected` (the attempt is audited as
  failed); a bulk target fails `credential_rejected` (or is excluded `credential_rejected` at
  planning) and that connection's remaining targets are deferred unsent; the agent's plan
  reason and `hangar_open_fix_pr` error code are `credential_rejected`. Contract: new
  `credential_rejected` in `BulkOutcome`, `BulkExclusionReason`, `RemediationError.code` and
  `AgentErrorCode`.
- A settings-patch preview no longer shows a setting as "unreadable" when the provider refused
  the credential; it fails as above. A withdrawn repository grant (403) on a bulk write stays
  `permission_denied`.

### Changed — CI rehearses the upgrade from v0.4.0 as well as v0.3.11

- The upgrade, backup and recovery rehearsal now starts from two releases, listed with their
  pinned images in `deploy/upgrade-starts.json`: v0.3.11, the last pre-Alembic release (the
  legacy reconcile, unchanged), and v0.4.0, the first Alembic-managed one. The Image workflow
  runs one `Upgrade & recovery rehearsal from <release>` job per start and platform; the go/no-go
  rehearsal runs both and its record requires a passing report from each (`recovery@v0.3.11`,
  `recovery@v0.4.0`).
- `scripts/ops/rehearse.py` takes `--from <release>` and checks what that start must see: from
  v0.3.11, `legacy_reconcile` and a `pre-alembic` backup; from an older managed revision,
  `schema.migrate.upgrade` and a backup named for that revision; at the same head (v0.4.0 today),
  `schema.migrate.current`, no migration signal and no backup. The read-only interrupted
  migration has nothing to interrupt at the same head and is reported `not-applicable`, never as
  a pass.
- A v0.4.0 seeded fixture, generated from the v0.4.0 source by
  `scripts/ops/make_legacy_fixture.py --release v0.4.0`, backs hermetic tests of the upgrade, a
  repeat upgrade, a restart and the rollback from v0.4.0.

### Fixed — release promotion waits out a lagging registry read (#267)

- After writing a tag, `scripts/release/promotion.py` reads it back for a bounded time before
  failing. It retries up to 6 reads with exponential backoff (1, 2, 4, 8 and 16 s, about 31 s in
  all), and only while the read returns nothing or the digest from before the write. GHCR
  answered that way just after successful writes while 0.4.0 was published, and the publish job
  had to be rerun three times.
- A tag that resolves to any other digest fails at once, because another write replaced it. A tag
  that never settles still fails closed.
- `verify` gets the same bounded retry. A mismatch that persists is still reported.

## [0.4.0] - 2026-12-22

### Added — catalog versions, preview checks and acceptance scopes (#263)

- The check catalog is versioned (now version 2) and each check records the version that
  introduced it; the stored policy records the catalog version it was reviewed at (migration
  `e7f1a3c5b9d2`; an existing policy reads as version 1).
- A check the policy has no entry for is **preview**: evaluated and shown on every repo, labelled
  *Preview · not scored*, and in neither the numerator nor the denominator. Score breakdowns
  report the preview count (and how many of them fail) separately. Upgrading never changes a
  score.
- The catalog shows "N new checks since your policy" with each preview check's group and tier.
  An operator accepts a preview check into the score fleet-wide (install scope), into one
  stored policy (policy scope), or for chosen repos (repo scope, from Repo Detail; withdrawable).
  Every accept opens on a dry-run impact preview — which repos' scores change and by how
  much — and applies only on confirm. API: `POST /policy/acceptance[/preview]`,
  `POST /policy/acceptance/withdraw[/preview]`.
- Score history annotations: every change to a scored check set (an acceptance, a withdrawal,
  a policy toggle) is recorded with who, when, scope and an annotation such as
  `+1 check (readme_badges)` — on the catalog (`GET /policy/history`) and on each repo's page.
- New Project-meta check **README badge block** (`readme_badges`, report tier, catalog v2,
  preview everywhere; catalog 33 → 34, "34 checks (1 in preview)"). It wants a
  `<!-- Badges -->` block under the README title in a fixed order — release, CI, CodeQL,
  coverage, security policy, license, then stack-specific — with no vanity or hard-coded status
  badges, and cross-checks each badge against the repo's other findings (CI names an existing
  workflow, CodeQL only with code scanning, security policy with `SECURITY.md`, license naming
  the detected license, MSRV for a Rust crate). A coverage badge is `unknown`: Hangar cannot see
  whether a coverage floor is gated. The README read reuses the content-addressed blob cache
  (#226); a first read of a typical GitHub repository costs 17 requests (was 16).
- Hangar's own README carries that badge block.

### Fixed — a fresh install and an upgraded one scored different check sets (#263)

- A fresh install enabled every check in the catalog while an existing install kept only the
  checks its stored policy named, so the same repository scored differently. Both now score
  catalog version 1 and show later checks as preview.
- `dependency_graph` (#110) was silently disabled on installs whose policy predates it; it is
  now listed as a preview check that can be accepted.

### Fixed — two upgrades from the same backup could produce different schemas

- Startup created a new table's indexes in an order that varied from one process to the next,
  and SQLite keeps schema objects in creation order, so restoring the same backup twice and
  upgrading it could yield two databases whose dumps differed. Indexes are now created in name
  order.

### Changed — GitHub Enterprise Cloud with data residency is experimental

- `*.ghe.com` tenants, which the add-connection flow already detects (spec 013), are now
  classified **experimental** like GitHub Enterprise Server, instead of deferred. No tenant has
  been run; the ledger records the change as a new scope decision (`DEC-2026-12-17`).

### Added — a `dependency_graph` check (#110)

- New Supply-chain check **Dependency graph enabled** (catalog 32 → 33). On GitHub it reads
  the dependency-review compare endpoint for the default-branch head, with the `contents: read`
  grant the file checks already use. It passes when the graph answers and fails on a public,
  non-fork repository whose graph is off. A repository can no longer show *Dependency review
  workflow present* passing while dependency review cannot run.
- A private or forked repository's refusal is `unknown`: GitHub gives the same answer there
  when Advanced Security is off. The fix is a deep link to the repository's security
  settings. Gitea reports the check `unknown` (unavailable). The disabled-graph response has
  not yet been observed on a real account (#255).
- Adding a check changes every repository's score denominator by one. Snapshots taken before
  upgrading show the new check as `unknown` (not evaluated) until their next sync.

### Changed — fewer provider requests per repository on each sync (#226)

- GitHub: signed-commit enforcement is read from the branch-protection body, so a protected
  branch costs one read instead of two and an unprotected one no longer costs a second 404.
  A typical unchanged repository now costs 12 requests per poll, 1 of them quota-consuming
  (was 13 and 2); 13 with the dependency-graph read #110 adds, still 1 quota-consuming. A repository with no readable head commit settles its file checks with one
  root-directory read instead of about 50 contents probes (65 → 13 requests).
- Gitea: the head tree and file texts are remembered by SHA and the topics come from the
  repository body when it lists them, so an unchanged repository costs 6 requests per poll
  (was 9) and an empty one 7 (was 68).
- Every check reaches the same result it did before; the counts are pinned per endpoint by
  the test suite and documented in [docs/sync-cost.md](docs/sync-cost.md). Real-provider
  measurement is still pending (#225).

### Fixed — every provider read records a rejected credential; agents see it; it is audited (#210)

- An agent verification read (`hangar_verify_fix`) and a remediation check (**Check with
  provider**: the PR read and its verification read) that the provider answers by refusing the
  connection's credential now mark the connection `rejected`, as sync does, instead of reading
  as a generic provider outage. The verification fails with `error_code: credential_rejected`;
  nothing is verified. A read the provider answers clears a recorded refusal; a rate limit,
  timeout or outage changes nothing.
- `GET /api/v1/agent/whoami` reports each in-scope connection's `credential_status` and
  `credential_rejected_at` (contract: `ConnectionScope`, new `CredentialState`).
- Entering or leaving the rejected state writes one audit entry (**Credential rejected** /
  **Credential no longer rejected**): actor `system` when Hangar detected it, the operator when
  a replace or reconnect cleared it. No entry or response carries the credential or the
  provider's error body.

### Security — the image applies Debian security updates (#253)

- The runtime stage runs `apt-get upgrade` on top of the digest-pinned `python:3.14-slim`, so
  OS fixes Debian has published since the base image was built are in the release. The release
  scan gate (fixable HIGH/CRITICAL findings block a release) failed without it.

### Fixed — a credential the provider rejected is a connection state (#210)

- A connection whose token or App key still decrypts but which GitHub or Gitea refuses (401,
  or a refused App installation-token mint) now reports `credential_status: rejected` with
  `credential_rejected_at` (when it was first seen), instead of `ok` until someone read the
  last sync attempt. `GET /api/v1/access` counts it under `credentials.rejected` with a
  `rejected-credentials` warning; neither surface carries the credential or the provider's
  error body.
- Replacing (`PUT /api/v1/providers/{id}/credential`) or reconnecting the credential clears
  it at once; a later call the provider accepts clears it too. A refusal mid-sync now stops
  the cycle and is named `credential_rejected` rather than failing every remaining repository
  as a generic error.
- **Migration `d4c1e8a7f3b6`** adds the nullable `connections.credential_rejected_at`
  (no backfill: nothing is inferred from earlier attempts).

### Added — go/no-go rehearsal of a frozen candidate (spec 017)

- **Go/no-go rehearsal** workflow (`.github/workflows/go-no-go.yml`): per claimed platform, freezes the
  candidate (image, revision, docs, quickstart, announcement draft, ledger) and rehearses clean install,
  protected access, scoped sync, stale-data recovery, score explanation, one reviewed PR, a verified
  pass, the audit review, backup restore and upgrade on that image. The operator steps run against a
  disposable real Gitea fleet the run creates (`scripts/release/operator_rehearsal.py`). It publishes
  nothing; `workflow_dispatch` with a pushed digest rehearses a candidate unchanged.
- **`scripts/release/go_no_go.py`**: `freeze`, `record` (recommendation `no-go`, `hold` or
  `ready-for-owner-decision`, never `go`), `promises`, `check-decision` (separate promote and announce
  approvals) and `verify-public` (read-only check of the public digest and quickstart after promotion).
- **`docs/release/go-no-go.md`**: the procedure, launch coverage and the pause, warn, withdraw and
  recovery-guidance triggers; a decision-record template, an announcement draft and a tester-feedback
  template. The final-digest real-fleet rehearsal, testers and sign-off are the owner's (#251).

### Added — agents can open the fix PR Hangar previewed (spec 012)

- **`hangar_open_fix_pr`** (MCP) and `POST /api/v1/agent/repos/{connection_id}/{repo_id}/checks/{check_id}/fix-pr`.
  For a `fix:pr` token, `hangar_get_fix_plan` now returns the exact `diff_preview`, a
  `proposed_change` and a 15-minute `plan_id` bound to the token, repository, check,
  evaluation, policy version, evaluated commit and change. Opening re-checks all of it and
  writes through the operator's single-repository remediation path: a PR from a review branch,
  never the default branch. Audited with the actor `agent:<token id>`.
- **Off by default.** `HANGAR_AGENT_FIX_PR` defaults to `false` until a real-provider run
  (#238) is recorded. `fix:pr` tokens need an explicit repository list and expire within 30
  days. Limits: `HANGAR_AGENT_FIX_PR_PER_TOKEN_DAILY` (10) and
  `HANGAR_AGENT_FIX_PR_PER_REPO_HOURLY` (3).
- **Migration `f2a9c4e7b1d3`** adds the `agent_fix_requests` table (starts empty).
- Invalid MCP arguments to a known tool now report `invalid_arguments` (previously every
  non-read tool name was `unknown_tool`).

### Changed — MCP is served by Hangar at `/mcp` over streamable HTTP (spec 016)

- **No local adapter.** Hangar serves its four MCP tools itself at `POST /mcp` (MCP streamable
  HTTP, stateless, JSON responses). Point Claude Code, Codex or any MCP client at
  `https://<your-hangar>/mcp` with `Authorization: Bearer <agent token>`
  ([docs/agent-mcp.md](docs/agent-mcp.md)).
- **Same door, same lock.** `/mcp` passes through the same access-middleware branch as
  `/api/v1/agent/`: `HANGAR_AGENT_ACCESS` must be on, forward-auth still requires the trusted
  proxy, and the agent token is checked on every request (revocation, expiry, access mode,
  issuer allowlist, 120 requests/min per token shared with `/api/v1/agent/`). A browser session,
  a forwarded identity or a token in a URL never opens it; a request with an `Origin` header is
  refused. Tools are listed and run only within the token's scopes and call the same services
  as the REST agent API.
- **Bounds.** 64 KiB request bodies, one JSON-RPC message per request, 256 KiB tool results;
  `GET`/`DELETE` on `/mcp` answer 405.
- **Proxy change (forward-auth):** route `/mcp` (exact path) past SSO alongside
  `/api/v1/agent/`, still through the trusted proxy and with the identity header stripped.
- **Breaking: `hangar-mcp` and the `[mcp]` extra are removed.** Replace the stdio server entry
  with the HTTP one ([migration](docs/agent-mcp.md#migrating-from-hangar-mcp-the-stdio-adapter)).
  The MCP SDK (`mcp~=1.30.0`) is now a server dependency, installed in the image from the
  lockfile. `hangar-fix` ships in the `hangar` package and now calls `/mcp`, with the same
  `HANGAR_MCP_URL` / `HANGAR_MCP_TOKEN[_FILE]` variables.

### Added — the first ten minutes (spec 014)

- **Quickstart with no checkout.** [`docs/quickstart.md`](docs/quickstart.md) goes from an
  empty directory to a running instance: two version-matched Compose files
  (`deploy/quickstart/`), a three-line `.env` with a generated key (never overwritten), one
  command and a health check. The files first ship in the release after 0.3.11.
- **An isolated demo.** `demo.compose.yaml` runs the fixtures as their own Compose project
  (`hangar-demo`: own container, volume and port 8001, no `.env`); every screen of a demo says
  so, every action on a fixture is labelled simulated, and leaving it (`down -v` on the demo
  file) cannot touch the real instance's volume. An instance that mixes fixtures with live
  connections is named on every screen.
- **First-run guide.** `GET /api/v1/first-run` and the overview panel walk through protecting
  access, the encryption key, a read-only connection, the first sync (with **Sync now** and
  **Retry sync**) and one failing check with its safest next action (a deep link, the fix
  preview or the check's guidance — never a write). Computed from stored state only.
- **Accessibility.** Skip link; keyboard-operable navigation, sorting and drill-down; visible
  focus; focus and document title follow the screen; CI pass and fail no longer differ by color
  alone; loading and errors are announced with retry; scorecard zero-results message; no
  sideways scrolling at 360 px.
- **Packaged journey in CI.** The `First run` workflow builds the image and runs the guide's
  own commands with Playwright driving the UI between them (demo, live, restart, leave the
  demo), under a 600 s budget to a useful demo.

### Fixed — first-run defects found by the journey (spec 014)

- The sidebar said "fail-closed / behind Traefik" in `disabled` mode, and guessed a mode while
  loading; it now states the actual mode only.
- Scorecard rows of same-named repositories on two connections collided (keyed by name only).
- At narrow widths the scorecard's hidden labels widened the page to 1568 px, and connection
  card buttons were pushed out of view.
- "Back" on a repository opened from a fresh link left the app.
- `deploy/.env.example` pinned the image to 0.1.0.

### Changed — least-privilege first fleet connection (spec 013)

- **Read-only by default.** The one-click GitHub App flow now asks only for read permissions
  unless *Writable* is ticked, and a connection is granted a write capability only when the
  installation's own permissions back it. Cards list the capabilities a connection cannot use
  and the exact grant each one needs, without prompting for wider access.
- **Installation outcomes.** An install that waits for approval, comes back without an
  installation, or is cancelled creates nothing. A return for an installation Hangar already
  knows reconnects that connection in place. A change of repository selection on GitHub
  triggers a resync.
- **Credential rejected.** A revoked or expired token, or an uninstalled or suspended App, is
  recorded as `credential_rejected`, with the last good data kept and no sample data shown.
  The card then offers *Reconnect* or *Replace credential*.
- **Same name, different connections.** Two connections with the same label or owner get
  distinct ids, so they no longer collide. Deselecting a repository also removes it as a fix
  target; its audit history is kept.
- **Qualification by path.** GitHub.com App, bring-your-own App, PAT, GHES, GHEC with data
  residency and Gitea 1.24 are each labeled *not verified against a live account* until a real
  read-only run is recorded (#239). See the new [connecting guide](docs/connecting.md). A CI
  job (`gitea-live.yml`) exercises the Gitea path against a real Gitea 1.24.6 container.
- **Breaking:**
  - An empty repository selection (`repo_allowlist: []`) now means *watch none*; it used to
    mean *watch all*. Use `null` for all.
  - `GET /api/v1/providers/github/app/new` now defaults to `writable=false`.
  - The App install no longer copies GitHub's repository selection into Hangar's selection;
    the installation's grant is read live.

### Docs — operator guide, support boundaries and reporting (spec 015)

- **README rewritten** for a first-time reader: who Hangar is for and not for, the version
  status (0.3.11 is the newest release and predates everything in this section; `latest`, `0`
  and `0.3` do not point at it), demo-data screenshots of the current build, pinned installs
  (version + digest), Gitea and every other path described as **experimental** to match the
  release ledger, the unchanged-poll cost stated as measured (it is not zero), where to report
  a bug versus a vulnerability, and the license (GNU AGPLv3) with the source link.
- **Operator guide** (`docs/operator-guide.md`), separate from development setup: support
  matrix, install, authentication, permissions, data stored and sent, network diagram, webhook
  reachability, polling limits, scoring examples, remediation tiers, backup, upgrade,
  uninstall, troubleshooting and a fresh-host walkthrough for a second person. The
  configuration reference moved from CONTRIBUTING.md to `docs/configuration.md`; CONTRIBUTING.md
  now covers development only.
- **Known limitations** for this release: `docs/known-limitations.md`.
- **Security reporting**: SECURITY.md states that GitHub private vulnerability reporting is not
  enabled on the repository (observed 2026-12-16) and adds a content-free *Security contact
  request* form as the interim route. The supported-version policy names version tags, and
  the seven-day acknowledgment is a target whose owner is still to be named (#237). The bug
  form asks for version and digest, access mode, provider and deployment, and tells reporters
  what to redact. The dead "discussions" link is gone.
- **Repository controls review** for #62: `docs/release/repository-controls.md`.
- **Link checking**: `scripts/check_links.py` checks every relative link and anchor in the
  published Markdown on every pull request, offline. The *Docs links* workflow fetches absolute
  links anonymously.

### Changed — bulk remediation runs from a reviewed, frozen plan (spec 011)

- **Plan → review → confirm.** A bulk fix for one check first lists every repository in the
  connection scope, each with its exact change (spec 009 preview, frozen by its digest) or the
  reason it is excluded. Confirm acts only on that selection, re-checking each target's
  connection, credential, write grant and current finding before writing through the
  single-repository path. Cancel, interrupted (crash or redeploy), resume and retry of failed
  targets are defined, and per-target history is durable, attributed and redacted.
- **Bounded.** One target at a time per connection, `HANGAR_BULK_CONCURRENCY` connections at
  once (default 2), at most 100 targets per run, and a quota floor below the poller's reserve.
- **Off by default for the beta.** `HANGAR_BULK_WRITES` defaults to `false` until a
  real-provider bulk run (#235) is recorded: plans can be reviewed but not confirmed, and
  single-repository fixes are unaffected. Set `HANGAR_BULK_WRITES=true` to opt in.
- **Breaking:** `POST /api/v1/checks/{check_id}/remediate-batch` is removed; use
  `/bulk-plans` and `/bulk-runs`. Explicit targets outside the requested connection scope now
  refuse the request (`422 target_out_of_scope`).

### Changed — remediation is verified by the provider (spec 009)

- **"Mark merged" is now "Check with provider"** on live connections. It reads the Hangar PR
  from GitHub or Gitea (open, closed without merging, merged) and records that as merge
  evidence. After a merge or a settings write, a fresh read of the repository decides the
  finding; that verification is recorded separately. A click, a merged PR or an accepted
  settings write is never a pass. If the provider is down, the error is recorded and nothing
  else changes. `POST …/merge` remains as an alias of the new `POST …/reconcile`.
  Demo connections keep the simulated merge, labelled *simulated*.
- **Preview before consent.** `GET …/remediation-preview` returns the exact diff or settings
  change, the review branch and its side effects. The remediate call can carry the
  preview's `plan_digest`; if the change has moved since the preview, it gets
  `409 plan_changed` and nothing is written.
- **Valid fix content (#203).** Every PR-tier fix writes real content:
  - MIT `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, `CODEOWNERS`, and an issue template with
    front matter;
  - Dependabot `version: 2` with a cooldown, or Renovate `minimumReleaseAge`;
  - `release-please-config.json`.

  A cooldown fix edits the existing config in place. A file Hangar cannot edit safely is
  refused, never replaced.
- **Idempotent retries keep your edits.** An open Hangar PR is reused. An existing review
  branch is reused, and a file already on it is not overwritten. A spent branch is replaced by
  `hangar/<check>-<sha7>`. No ref is ever updated or deleted.
- **Security updates** enable alerts first (disclosed in the preview), then read back both
  settings. A partial completion is reported and audited as `partial`.
- **Audit**: every attempt is recorded with a structured `outcome` and `check_id`, including
  failed corrections, merge evidence and verification results.
- **Migration `c9f0d2e4a6b8`** (applied automatically) adds the evidence columns. It converts a
  live connection's stored `fixed` (decided by a click or a write, never a read) to `merged` or
  `applied`, so those findings show the provider's state until checked again.

### Added — agent fix workflow (spec 010)

- **`hangar-fix`** (installed with `hangar[mcp]`): an operator-invoked fix workflow for coding
  agents in three modes — assessment only, prepare a local patch, or open one PR. It uses the
  read-only MCP tools unchanged, needs no Hangar write tool, and keeps its files outside the
  target repository. Rules are enforced, not just written down: mode, isolated worktree, edits
  only to declared files, no silencing/test dilution/invented contacts, validation with the
  project's own declared commands, no PR after failed validation, no duplicate or empty PR,
  never a push to the default branch, verification only after the merge at the merged revision.
- Portable instructions for **Claude Code** and **Codex** (`hangar-fix instructions --client …
  --install`), example invocations and a PR template. See `docs/agent-workflow.md`.
- A hermetic end-to-end suite (`backend/tests/e2e_agent_workflow/`). The real-agent,
  real-provider run is owner verification (#231).

### Changed — default sync cycle size

- `HANGAR_SYNC_REPOS_PER_CYCLE` now defaults to **100** (was 500). A connection of up to 100
  repositories is still refreshed every cycle; larger connections rotate, least recently
  attempted first. Set it higher for big fleets — on GitHub the quota allowance
  (`HANGAR_SYNC_QUOTA_SHARE`) bounds a cycle either way. See `docs/sync-cost.md`.

### Added — agent access over MCP, read-only (spec 008)

- **Opt-in agent channel** (`HANGAR_AGENT_ACCESS=true`, off by default). Operators issue
  scoped, expiring agent tokens on **Providers → Agent access** (shown once; stored as a
  SHA-256 digest) and revoke them at any time. Tokens are accepted only under
  `/api/v1/agent/`, inside the same access boundary as the UI, and are bound to the access
  mode and issuer they were created under. In forward-auth deployments the proxy must route
  `/api/v1/agent/` past SSO over the trusted path — see `docs/agent-mcp.md`.
- **`hangar-mcp` stdio adapter** (`pip install 'hangar[mcp]'`, MCP SDK `mcp~=1.30.0`, MIT) with
  four tools: `hangar_resolve_repo`, `hangar_list_findings`, `hangar_get_fix_plan` and
  `hangar_verify_fix`. Verification reports a pass only from a fresh provider read evaluated
  without the remediation overlay. Opening fix PRs from an agent is deferred (#220).
- **Migration `e8a6c0de4a11`** adds the `agent_tokens` and `agent_verifications` tables
  (applied automatically at startup).

### Security — operator access boundary (spec 003)

**Upgrade notes — these refuse configurations earlier releases accepted.** Hangar now names
every problem at startup and exits; fix the listed variables and restart.

- **`HANGAR_ACCESS_MODE` is the selector.** The legacy `HANGAR_FORWARD_AUTH=enabled|disabled`
  is read only when `HANGAR_ACCESS_MODE` is unset (with a deprecation warning); setting both
  to different modes, or an unrecognized legacy value, is refused. If your `deploy/.env` still
  sets `HANGAR_FORWARD_AUTH=enabled`, replace it with `HANGAR_ACCESS_MODE=forward-auth`.
- **forward-auth** now requires `HANGAR_FORWARD_AUTH_ALLOWED_USER` and proxy trust
  (`HANGAR_TRUSTED_PROXY_SECRET` of 32+ characters and/or `HANGAR_TRUSTED_PROXY_CIDR`;
  `0.0.0.0/0` / `::/0` are refused).
- **oidc** now requires `HANGAR_OIDC_ALLOWED_USERS` and/or `HANGAR_OIDC_ALLOWED_GROUPS`, and a
  dedicated `HANGAR_SESSION_SECRET` (32+ characters, different from `HANGAR_SECRET_KEY`; it no
  longer falls back to it — sessions signed by that fallback end once). Sessions must carry an expiry and are
  re-checked against the current allowlist on every request.
- **Bind.** `disabled` mode is loopback-only unless `HANGAR_ALLOW_PUBLIC_BIND=true`. The image
  now starts with `python -m hangar`, which binds `HANGAR_HOST`/`HANGAR_PORT`; the Compose
  files set `HANGAR_ALLOW_PUBLIC_BIND=true` because the container's published port is the
  boundary. In `forward-auth` and `oidc` a wildcard bind in a bridge-networked container
  (Hola, Compose) needs no opt-in: it is refused only if an interface it covers has a public
  address, or the interfaces cannot be read.
- **Credentials.** A connection now always requires a credential; a credential-less connection
  is no longer served sample data (#205) — only seeded demo fixtures are, and they are labeled
  Demo. A connection whose credential is missing or unreadable reports so and fails closed.
  `HANGAR_SECRET_KEY` values that are neither a Fernet key nor 32+ characters are refused;
  `HANGAR_SECRET_KEY_PREVIOUS` rotates stored secrets to a new key at startup.
- **Compose.** `deploy/docker-compose.example.yml` now passes `deploy/.env` through
  `env_file`, so every documented setting reaches the container.

### Added

- `GET /api/v1/access` — the secret-free access posture (support export), shown as a banner in
  the UI and in the Add-connection dialog before a provider is connected.
- `PUT /api/v1/providers/{id}/credential` — replace a connection's credential or replace/clear
  its webhook secret.
- `deploy/acceptance/run.sh` — packaged-stack acceptance for the access boundary.

## Released

- **0.5.5** – 2027-01-01 – in platform mode the agent paths answer only the platform (`HANGAR_AGENT_PLATFORM_PEERS`, with `local`; forwarding headers refused; Host must be the container's own address); outsiders get what an unknown path gets; Hangar's MCP URL is no longer shown in platform mode; the Hangar wordmark, monogram and palette
- **0.5.4** – 2026-12-31 – platform-managed agent auth (`HANGAR_AGENT_AUTH=platform`: no token issuance, only the service token); scope the service token to chosen connections and verify, with its own budgets and a verify lock; removed connections are dropped from every agent scope and their ids never reused; the agent-access switch shows a pending state while its confirmation is open
- **0.5.3** – 2026-12-27 – switch agent access (MCP) on and off from Hangar (with an operator lock); a read-only service token for an MCP front end (`HANGAR_AGENT_SERVICE_TOKEN`), with verify opt-in and bounded; failed agent sign-ins throttled per real client (`HANGAR_FORWARDED_ALLOW_IPS`); the connection menu closes on an outside click or Escape
- **0.5.2** – 2026-12-26 – use an existing Hangar GitHub App (and its security hardening); the App name is checked before one is created; connection dots show health and say read-only in words; the accept preview states why a repository's score does not change, with a refresh offer
- **0.5.1** – 2026-12-24 – private vulnerability reporting check (catalog v3 preview); secret scanning and dependency review count only on public repositories unless overridden; `release_please` suppressed for Hangar's own repository; dependency updates (SQLAlchemy 2.1, vitest 5, jest-dom 8, jsdom 31)
- **0.5.0** – 2026-12-23 – check applicability (spec 018), lockfile for Go/Ruby/PHP/Pipenv, no-CI repositories fail `ci_workflow_green`, credential rejections on remediation writes, upgrade rehearsal from 0.4.0
- **0.4.0** – 2026-12-22 – access boundary, agent access over MCP at `/mcp`, verified remediation, least-privilege first connection, first-run journey, operator docs, go/no-go rehearsal (specs 003–017), catalog versions and preview checks (#263)
- **0.3.11** – 2026-07-07
- **0.3.10** – 2026-07-07 – auto-refresh a connection after connect / repo-select
- **0.3.9** – 2026-07-07 – reconcile missing DB columns on startup
- **0.3.8** – 2026-07-07
- **0.3.0 – 0.3.7** – 2026-07-07 – catalog & policy page, provider connection management
- **0.2.0** – 2026-07-07
- **0.1.0** – 2026-06-28 – initial release

[Unreleased]: https://github.com/get2knowio/hangar/compare/v0.5.4...HEAD
[0.5.4]: https://github.com/get2knowio/hangar/compare/v0.5.3...v0.5.4
[0.5.3]: https://github.com/get2knowio/hangar/compare/v0.5.2...v0.5.3
[0.5.2]: https://github.com/get2knowio/hangar/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/get2knowio/hangar/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/get2knowio/hangar/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/get2knowio/hangar/compare/v0.3.11...v0.4.0
