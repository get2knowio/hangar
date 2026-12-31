# Hangar operator guide

This is the guide for **running** Hangar: installing it, putting it behind authentication,
connecting providers, understanding what it stores, sends and costs, keeping it backed up and
upgraded, removing it, and getting help. Developing Hangar is a separate guide:
[CONTRIBUTING.md](../CONTRIBUTING.md).

**Which version this describes.** This guide describes the current `main` branch. The newest
published release is **0.5.4**; anything listed under `[Unreleased]` in the
[CHANGELOG](../CHANGELOG.md) is not in it yet. 0.3.11 and earlier predate the access-mode
settings; if you run 0.3.11, follow
[its own README](https://github.com/get2knowio/hangar/blob/v0.3.11/README.md) instead. Where a
section depends on the version, it says so.

**What is proven.** Each statement below about what Hangar does is backed by the release
ledger ([`docs/release/LEDGER.md`](release/LEDGER.md)), which records the evidence and its
class. Today almost all of it is *mocked* (in-process tests with simulated providers) or
*packaged* (CI runs of the built image). Nothing has been recorded against a real provider yet.
The [support matrix](#support-matrix) and [known limitations](known-limitations.md) say what
that means for you.

- [Support matrix](#support-matrix)
- [Install a pinned image](#install-a-pinned-image)
- [Authentication](#authentication)
- [Connect a provider and grant permissions](#connect-a-provider-and-grant-permissions)
- [Data stored and data sent](#data-stored-and-data-sent)
- [Network diagram](#network-diagram)
- [Webhook reachability](#webhook-reachability)
- [Polling limits](#polling-limits)
- [Scoring examples](#scoring-examples)
- [Remediation tiers](#remediation-tiers)
- [Backup](#backup)
- [Upgrade and rollback](#upgrade-and-rollback)
- [Uninstall](#uninstall)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)
- [Getting help](#getting-help)
- [Fresh-host walkthrough (second-person check)](#fresh-host-walkthrough-second-person-check)

---

## Support matrix

The beta's scope is the maintainer's recorded decision `DEC-2026-12-15` in the
[release ledger](release/LEDGER.md). Its **included** scope: self-hosted Docker Compose,
SQLite, GitHub.com through a GitHub App, the read-only path, one authenticated deployment
(forward-auth or OIDC), one real content fix through a pull request, and a single operator.

Classifications are the ledger's, word for word. **No path is classified *supported* yet**:
that needs a packaged or real-provider run recorded against a release, and none has been.

| Path | Permission | Access mode | Database | Arch | Classification |
|---|---|---|---|---|---|
| GitHub App (github.com) | read-only | forward-auth, oidc, disabled (loopback) | SQLite | amd64 | experimental |
| GitHub App (github.com) | write (fix PRs) | forward-auth, oidc | SQLite | amd64 | experimental |
| GitHub App (github.com) | read-only | forward-auth | SQLite | **arm64** | experimental |
| GitHub App (github.com) | read-only | forward-auth | **Postgres** | amd64 | experimental |
| GitHub personal access token | read-only, write | forward-auth | SQLite | amd64 | experimental |
| GitHub Enterprise Server | read-only | forward-auth | SQLite | amd64 | experimental |
| GitHub Enterprise Cloud with data residency (`*.ghe.com`) | read-only | forward-auth | SQLite | amd64 | experimental |
| Gitea | read-only, write | forward-auth | SQLite | amd64 | experimental |

What each classification means:

- **experimental**: implemented and covered by automated tests against *simulated* providers
  (and, for the image, by CI runs on GitHub-hosted runners); never run against that real
  provider or host. Expect gaps; report them.
- **deferred**: not offered. The code may contain pieces of it; do not rely on them.

What is tested on every pull request, by class:

| Area | Mocked (in-process) | Packaged (built image in CI) | Real provider |
|---|---|---|---|
| Startup gate, access modes, bind gate | yes | forward-auth acceptance script exists; recorded run pending ([#209](https://github.com/get2knowio/hangar/issues/209)) | — |
| GitHub and Gitea detection, remediation, webhooks | yes | — | pending ([#225](https://github.com/get2knowio/hangar/issues/225), [#233](https://github.com/get2knowio/hangar/issues/233)) |
| Image start, health, SPA, upgrade from 0.3.11, backup/restore rehearsal | — | yes, amd64 and arm64 on native runners | — |
| Postgres | no | no | — |

Versions of the providers themselves (which GHES or Gitea release) are **untested**: no
version has been run. The per-path detail, including what you lose on each, is the
*Support matrix* section of the [ledger](release/LEDGER.md).

## Install a pinned image

Hangar runs as one container from `ghcr.io/get2knowio/hangar`, normally with Docker Compose.
The step-by-step first run is the **quickstart**, [`docs/quickstart.md`](quickstart.md); this
section is what to pin and why.

**Pin a version tag *and* its digest.** Write the image as
`ghcr.io/get2knowio/hangar:<version>@sha256:<index digest>` (for Compose, in `HANGAR_IMAGE`).
The digest is the identity; the tag is for reading.

- **The newest release is 0.5.4**:
  `ghcr.io/get2knowio/hangar:0.5.4@sha256:3235d2e25fc6972c51ec8eb9e8a26b73ea684c30a9531f869f87fdcb71b2655c`, published
  through the gated, signed pipeline (spec 005). The previous one, 0.5.3, is
  `ghcr.io/get2knowio/hangar:0.5.3@sha256:d73691929f500209f2a14289af43c299eee0cef656c9fda5250dd510d6394cbc`,
  before it 0.5.2 is
  `ghcr.io/get2knowio/hangar:0.5.2@sha256:8a7efda4a5da01b95280500bdce2dafc1591f12168c91e0dab2b147db7f0a4a7`,
  then 0.5.1 is
  `ghcr.io/get2knowio/hangar:0.5.1@sha256:1ff0ebd2b95aae85a1fbfffcdb9f52bde52a4bfce2e594d77a13a5022fd490b1`,
  then 0.5.0 is
  `ghcr.io/get2knowio/hangar:0.5.0@sha256:fa44c1f653421dfbd3b012ad270832b790c1c73b343fb210928f0a93d9902e22`,
  and before that 0.4.0 is
  `ghcr.io/get2knowio/hangar:0.4.0@sha256:ed89b5668749a6893bbd0f5cb6a56c7e12e04ad53ef8d51db3515f31d3f9e4c7`.
- **`latest`, `0` and `0.5` point at 0.5.4, `0.4` at 0.4.0, and `0.3` at 0.3.11** (ledger claim
  `REL-TAGS`, observed anonymously on 2026-12-31 with `python scripts/release_ledger.py compare`).
  They move with each release, so pin the version and digest anyway.
- **0.3.11 and earlier are unsigned** and carry no provenance. 0.3.11 is
  `ghcr.io/get2knowio/hangar:0.3.11@sha256:fd57a43e07e796d204d5b181ac712f8260f8ebbe464522b5a62708dc512c9c77`.
  It does not have the settings this guide describes (see the version note at the top).
- **Releases from the spec 005 pipeline onward** (0.4.0 and later) publish a release record with
  the digest and the commands to verify the signature and provenance before you run it:
  [image-verification.md](release/image-verification.md).
- **To run something newer than 0.5.4** (anything under `[Unreleased]`), build the image from
  source (`deploy/docker-compose.yml` builds it; see the quickstart).

Platforms: `linux/amd64` and `linux/arm64`, each smoke-tested on native hardware in CI. arm64
is classified experimental for the beta.

Configuration is environment variables only; the complete list is the
[configuration reference](configuration.md), and the commented example file is
[`deploy/.env.example`](../deploy/.env.example). Generate the credential-encryption key before
the first start and keep it in a secret store, not only next to the data:

```bash
openssl rand -base64 32 | tr '+/' '-_'     # a Fernet key for HANGAR_SECRET_KEY
```

## Authentication

Hangar never uses GitHub or Gitea as its login: identity is decoupled from provider
credentials. You choose one access mode with `HANGAR_ACCESS_MODE`; **if none is set, Hangar
refuses to start**. The current posture (mode, who may enter, proxy trust, TLS and key status)
is shown under **Providers & access** and served, without secrets, at `GET /api/v1/access` —
also the diagnostic to attach to a bug report.

| | `disabled` (evaluation) | `forward-auth` | `oidc` |
|---|---|---|---|
| Who may enter | everyone who can reach the port | `HANGAR_FORWARD_AUTH_ALLOWED_USER` (required) | `HANGAR_OIDC_ALLOWED_USERS` and/or `_GROUPS` (at least one required) |
| Audit actor | `HANGAR_OPERATOR` | the identity header value | `HANGAR_OIDC_USERNAME_CLAIM` (default `email`, else `sub`) |
| Proxy trust | — | `HANGAR_TRUSTED_PROXY_SECRET` (≥32 chars) and/or `HANGAR_TRUSTED_PROXY_CIDR` (required) | — |
| Logout / expiry | — | owned by the proxy/IdP session | `/auth/logout` clears the cookie; `HANGAR_SESSION_MAX_AGE_SECONDS`; every request re-checks expiry and the allowlist; rotating `HANGAR_SESSION_SECRET` signs everyone out |
| TLS | none (loopback) | at the proxy | at the proxy; IdP trust via the system store or `HANGAR_OIDC_CA_BUNDLE` (private CA) |
| Bind | loopback, or `HANGAR_ALLOW_PUBLIC_BIND=true` behind a loopback-only publish | private network; public needs `HANGAR_ALLOW_PUBLIC_BIND` | same |

**`disabled` means no access control.** It is for evaluation on your own machine: Hangar
warns at startup and shows a banner, and it refuses a non-loopback bind unless you
acknowledge it. The example Compose file publishes the port on `127.0.0.1` only. Never widen
that publish while in `disabled`.

**Refused at startup** (every problem is named at once): no mode; `HANGAR_ACCESS_MODE` and the
deprecated `HANGAR_FORWARD_AUTH` disagreeing; forward-auth without an allowed user or without
proxy trust, a `0.0.0.0/0` CIDR, or a proxy secret under 32 characters; oidc without issuer,
client id, client secret, an allowlist or a dedicated `HANGAR_SESSION_SECRET` (≥32 characters,
different from `HANGAR_SECRET_KEY`), with a missing CA bundle, or with an `http://` redirect
URL while cookies are Secure; an unusable `HANGAR_SECRET_KEY`; `disabled` on a non-loopback
bind (or any mode on a public bind) without `HANGAR_ALLOW_PUBLIC_BIND`. **Warned**: evaluation
mode, the legacy selector, an acknowledged public bind, a trusted CIDR broader than /24 with no
proxy secret, restrictions the active mode ignores, disabled IdP TLS verification, a derived
(non-Fernet) key.

**The bind gate checks the real bind.** The image binds `HANGAR_HOST:HANGAR_PORT`
(`0.0.0.0:8000` inside its own network namespace), so the Compose files set
`HANGAR_ALLOW_PUBLIC_BIND=true` and publish the port on `127.0.0.1` only. A wildcard bind
counts as public only when an interface it covers has a public address (or the interfaces
cannot be read); in a bridge-networked container `forward-auth` and `oidc` start without the
opt-in. Run with `--network host` on a machine with a public address and Hangar refuses to
start without it.

**Paths Hangar serves without its own identity check**, in every mode: `/health` and
`/api/v1/health`; the SPA shell (`/`) and `/assets/*`; the API description (`/docs`,
`/redoc`, `/openapi.json` — the schema, no data); `/auth/*` (the OIDC login flow, which guards
itself); and `/api/v1/webhooks/{connection_id}`, which is authenticated by its HMAC signature
instead. With agent access on (the switch on Providers → Agent access, defaulting to
`HANGAR_AGENT_ACCESS`), `/mcp` and `/api/v1/agent/` are authenticated by an
operator-issued agent token in the `Authorization` header instead of the operator's identity
(in forward-auth mode the request must still arrive through the trusted proxy); with it off,
both are refused. Everything else needs an admitted identity. A forward-auth proxy in front still
authenticates whatever you route through it; see [Webhook reachability](#webhook-reachability)
for the path that must bypass it, and [agent-mcp.md](agent-mcp.md) for routing the agent paths
around SSO.

### forward-auth (reverse proxy)

The reference is **Traefik + Authentik**; the commented labels are in
[`deploy/docker-compose.yml`](../deploy/docker-compose.yml).

- Set `HANGAR_ACCESS_MODE=forward-auth` and attach the proxy's forward-auth middleware to the
  Hangar router.
- Hangar reads the username from `HANGAR_FORWARD_AUTH_USER_HEADER` (Authentik:
  `X-authentik-username`) and admits only `HANGAR_FORWARD_AUTH_ALLOWED_USER`.
- The header is trusted **only** when the request carries `HANGAR_TRUSTED_PROXY_SECRET` as
  `X-Hangar-Proxy-Secret` (preferred; add it with a Traefik `headers.customRequestHeaders`
  middleware) and/or comes from `HANGAR_TRUSTED_PROXY_CIDR`. Use the proxy network's own
  subnet, not `172.16.0.0/12`: that range contains the Docker bridge gateway, so a process on
  the host reaching the published port would otherwise be trusted. A forged header sent
  directly to the app is rejected.
- Logout and session expiry belong to the proxy/IdP.

### oidc (Hangar is the login)

Hangar is a confidential OpenID Connect client (Authorization Code + PKCE) against your own
IdP (Authentik, Keycloak, …) and keeps the session in a signed, httpOnly cookie.

1. Register Hangar at your IdP as a **confidential** application with redirect URI
   `https://hangar.<domain>/auth/callback`; note the issuer URL, client id and client secret.
2. Set `HANGAR_ACCESS_MODE=oidc`, `HANGAR_OIDC_ISSUER`, `HANGAR_OIDC_CLIENT_ID`,
   `HANGAR_OIDC_CLIENT_SECRET`, a dedicated `HANGAR_SESSION_SECRET` and, behind a TLS proxy,
   `HANGAR_OIDC_REDIRECT_URL`.
3. Restrict who may sign in with `HANGAR_OIDC_ALLOWED_USERS` and/or
   `HANGAR_OIDC_ALLOWED_GROUPS` (claim name `HANGAR_OIDC_GROUPS_CLAIM`).
4. For an IdP behind a private CA, mount its PEM bundle and set `HANGAR_OIDC_CA_BUNDLE`.

OIDC still wants TLS at the proxy but no forward-auth middleware. For local http testing set
`HANGAR_SESSION_COOKIE_SECURE=false`.

The packaged acceptance script for the access boundary is
[`deploy/acceptance/README.md`](../deploy/acceptance/README.md); its recorded run against a
real proxy and IdP is pending ([#209](https://github.com/get2knowio/hangar/issues/209)).

## Connect a provider and grant permissions

The full connection walkthrough — GitHub App, personal access token, GitHub Enterprise, Gitea
— and the **permissions-by-signal table** (which grant each check needs, and what reads as
`unknown` without it) are in [`docs/connecting.md`](connecting.md). The per-check grants are
also generated from the code into [`docs/checks.md`](checks.md). In short:

- **Connect with GitHub** (Providers → Add connection) creates *your own* GitHub App from a
  manifest and sends you to GitHub's install screen. The App asks for read access to
  *metadata*, *administration* (branch protection and repository settings), *security events*
  (code scanning), *vulnerability alerts* (Dependabot) and organization *members* (the 2FA
  check). It asks for *contents* and *pull requests* **write** only when you tick *Writable*,
  so Hangar can open fix pull requests. Webhooks are off on the App it creates. Set
  `HANGAR_BASE_URL` to the browser URL of your instance: the App's callbacks are browser
  redirects, so a LAN-only Hangar works.
- **Organizations**: an App is private by default and installable only on your own account.
  To install it on an organization, set `HANGAR_GITHUB_APP_PUBLIC=true` before connecting
  ("public" means installable elsewhere, not listed on the Marketplace; Hangar still holds the
  only private key).
- **Gitea** (experimental): a scoped token with `read:repository` and `read:organization`,
  plus `write:repository` only for fix pull requests. Signals Gitea has no equivalent for
  (vulnerability alerts, secret and code scanning, Actions workflow permissions, organization
  2FA) read `unknown`, never pass or fail.
- **Least privilege**: a connection is read-only unless you declare it writable. A check whose
  fix needs a grant the connection lacks falls back to a deep link or a report.
- **Removing** a GitHub App connection uninstalls that installation; removing the App's last
  connection also forgets its stored keys and links you to GitHub to delete the App itself
  (there is no API for that last step).

## Data stored and data sent

**Stored** — everything is in one database (SQLite at `/data/hangar.db` on the `hangar-data`
volume by default):

| What | Notes |
|---|---|
| Connections: provider, label, host, owner/org, selected repositories, declared capabilities | |
| Provider credentials: tokens, GitHub App private key, webhook and client secrets | **encrypted** with `HANGAR_SECRET_KEY` (Fernet); without the key they are unrecoverable |
| Per-repository snapshots: description, default branch, check results and their reasons, `.hangar.json` suppressions and reasons, open pull-request titles and numbers, CI status, alert counts by severity, release lag, license identifier, the evaluated commit SHA | from the provider's API; repository files are read during a sync but not stored — only the check outcome is kept |
| Remediations, bulk runs and their targets | check, review branch, pull-request URL and state, settings read-back, verification; a bulk run also keeps each target's frozen plan (the exact proposed change) and outcome |
| Audit log | who (the identity from your access mode), what, which repository, when, outcome |
| Policy, agent tokens (hashed) and agent verifications | |

The full inventory with what survives a restore is in
[operations/README.md](operations/README.md#what-has-to-survive-the-persistent-state-inventory).
The key, the session and proxy secrets, and `deploy/.env` are **not** in the database or the
backups.

**Sent** — Hangar makes outbound requests only to:

- each connection's provider API (`api.github.com`, `<host>/api/v3` for GHES,
  `api.<tenant>.ghe.com`, or `<gitea>/api/v1`), with that connection's credential;
- your OIDC identity provider, in `oidc` mode (discovery, keys, token exchange).

There is no telemetry and no update check. **In your browser**, the SPA loads its fonts from
Google Fonts (`fonts.googleapis.com`, `fonts.gstatic.com`), which sends your browser's IP
address and user agent to Google; the Connect-with-GitHub flow redirects your browser to
GitHub. Logs go to the container's stdout as JSON and never contain a secret.

## Network diagram

```text
                 your browser
                      │  HTTPS (forward-auth or oidc), or http://127.0.0.1:8000 in `disabled`
                      ▼
   ┌───────────────────────────────────┐        ┌──────────────────────────────┐
   │ reverse proxy (Traefik + TLS)     │◀──────▶│ IdP (Authentik, Keycloak, …) │
   │ forward-auth: authenticates,      │  login │ oidc: Hangar talks to it     │
   │ injects identity header + secret  │        │ directly (discovery/JWKS)    │
   └───────────────┬───────────────────┘        └──────────────────────────────┘
                   │ proxy network (private)
                   ▼
   ┌───────────────────────────────────┐   outbound HTTPS, per connection credential
   │ hangar container :8000            │──────────────────────────────────────────▶ GitHub /
   │ API + SPA + poller                │                                            GHES /
   │ volume hangar-data: /data         │◀ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ Gitea
   └───────────────────────────────────┘   optional inbound webhooks,
                                           POST /api/v1/webhooks/{connection_id} (HMAC)
```

Nothing listens except the container's port 8000. Inbound traffic from a provider happens
only if you configure webhooks; without them the poller keeps data fresh on its own.

## Webhook reachability

Webhooks are **optional**: they make CI status and pull-request changes show up sooner. The
poller does the work either way.

- **Off by default.** The App that Connect-with-GitHub creates has webhooks disabled. A
  connection accepts deliveries only when it has a webhook secret (its own, or the global
  `HANGAR_WEBHOOK_SECRET`); without one, deliveries are refused (fail-closed).
- **URL**: `https://<your Hangar host>/api/v1/webhooks/<connection_id>`. The provider must be
  able to reach it, so it needs a route from the internet (GitHub.com) or from your GHES/Gitea
  host. A LAN-only Hangar cannot receive GitHub.com webhooks; it does not need to.
- **The proxy must let this one path through without forward-auth**: GitHub and Gitea cannot
  log in. Hangar authenticates it by HMAC (`X-Hub-Signature-256` on GitHub, `X-Gitea-Signature`
  on Gitea) and refuses unsigned or forged deliveries. Route only
  `/api/v1/webhooks/` around the forward-auth middleware, nothing broader.
- **What is used**: GitHub `check_suite` and `workflow_run` (CI status) and `pull_request`
  opened/reopened/closed; Gitea `status` (commit status) and `pull_request`. Other events are
  accepted and ignored.

## Polling limits

The poller interrogates each connection in the background; page loads read the stored
snapshot and never call the provider. The defaults and the arithmetic are in
[sync-cost.md](sync-cost.md); the knobs are in the [configuration reference](configuration.md).

| Setting | Default | Effect |
|---|---|---|
| `HANGAR_POLL_INTERVAL_SECONDS` | 300 | how often each connection is polled |
| `HANGAR_SYNC_REPOS_PER_CYCLE` | 100 | repositories interrogated per connection per cycle; larger connections rotate |
| `HANGAR_SYNC_QUOTA_SHARE` | 0.8 | share of the provider-reported hourly quota the poller may spend; the rest is a reserve for your own actions |
| `HANGAR_STALE_AFTER_SECONDS` | 900 | when a snapshot is marked stale |
| `HANGAR_DISCOVERY_MAX_REPOS` | 5000 | repository-listing cap per connection |

What an unchanged repository costs: most GitHub reads are conditional (ETag), but **an
unchanged poll is not free**. In the mocked measurement a typical unchanged repository costs
one quota-consuming request per cycle, plus one for each read that answers 404 (an
unprotected branch, no release, no code scanning), because a 404 cannot be revalidated;
ETags are kept in memory, so a restart pays one full read;
Gitea sends no conditional requests, though an unchanged repository re-reads no tree or file.
Whether GitHub charges for its 304 answers has not been measured against a real organization
([#225](https://github.com/get2knowio/hangar/issues/225)). At the defaults on GitHub
(5,000 requests per hour) the poller spends at most about 4,000 per hour and leaves about
1,000 in reserve, and a fleet of up to about 100 repositories per connection is refreshed every
cycle.

## Scoring examples

A repository's score is the share of the checks that apply to it which it passes:

```text
denominator = checks enabled in the policy − checks the repo suppresses in .hangar.json
              − checks that do not apply to the repo
score       = round((verified passes + simulated demo fixes) ÷ denominator × 100)
coverage    = round((denominator − unknown) ÷ denominator × 100)
```

**Example 1 — a typical repository.** The policy enables every check of catalog
version 1 — all but one (`readme_badges`, added in version 2, is in preview: shown, not scored) — and the repository
suppresses 3 in `.hangar.json`, so the denominator is 30. The last sync read 24 passes, 3
failures, 1 open fix pull request (pending) and 2 it could not determine (for example
secret scanning without the grant). Score = round(24 ÷ 30 × 100) = **80%**; coverage =
round(28 ÷ 30 × 100) = **93%**. The pending PR does not count as a pass until it merges *and* a
fresh read passes the check.

**Example 2 — lost access never raises a score.** The same repository after its connection
loses a grant that 4 of its passing checks need: those 4 become `unknown` (missing permission). They stay in the
denominator, so the score falls to round(20 ÷ 30 × 100) = **67%** and coverage to **80%**.

**Example 3 — a check that does not apply.** A repository with no Dockerfile at its root has
no base images to pin, so `pinned_deps` is *not applicable* there: it leaves the denominator
instead of passing vacuously or failing. With 24 passes over 30 applicable checks before, the
repository that also lacks a Dockerfile scores round(24 ÷ 29 × 100) = **83%**, and its
breakdown reads `24 ÷ 29 scored · 1 not applicable`. A not-applicable check is never a pass.
If the fact cannot be read (say the tree is refused), the check stays in the denominator as
`unknown` (*applicability undetermined*). You can override applicability either way with a
reason — Repo Detail → *Applicability…*, or the catalog's *Overrides…* for several repos;
see [scoring.md → Applicability](scoring.md#applicability). An *applies* override makes the
check count; it never makes a pass of nothing: on a repository with no Dockerfile, a forced
`pinned_deps` reads `unknown` (*override: nothing to inspect*), not a pass.

**Example 4 — nothing to measure.** A repository that suppresses every enabled check has no
score: the UI shows `—` *not measured* with the reason `all_suppressed`, never 100%.

Fleet compliance is the mean of the measured repositories' scores. Every number can be traced
from the Overview to the finding and its catalog entry: [scoring.md](scoring.md). The 35 checks
and what each provider observes: [checks.md](checks.md). A check added in a later catalog
version starts in preview until you accept it into the score, for the whole install or for
chosen repos: [scoring.md → Catalog versions and preview
checks](scoring.md#catalog-versions-and-preview-checks).

## Remediation tiers

Each check has a native tier, evaluated **per connection**:

| Tier | What Hangar does |
|---|---|
| **Report** | Shows the finding and its evidence. Nothing to apply. |
| **Deep-link** | Links you to the exact settings page; you make the change. |
| **PR** (`API · PR`) | Opens a pull request that adds or edits a file, on a review branch. |
| **API** | Applies a scoped settings change through the provider API. |

A PR or API tier degrades to deep-link, then report, when the connection lacks the grant or
the platform lacks the setting. Every fix is started by you, shows its exact change before you
confirm (a preview bound to the request by its digest), is idempotent (an existing Hangar pull request or branch is reused),
never pushes or force-pushes, and is written to the audit log with its outcome. A fix counts
only when a **fresh read of the provider** passes the check; a click, a merged pull request or
an accepted settings write is recorded as evidence, not as a pass. Real-provider proof of this
is pending ([#233](https://github.com/get2knowio/hangar/issues/233)).

If the provider refuses the connection's credential while previewing or applying a fix (the
token expired or was revoked, or the App was uninstalled), the fix fails with
`credential_rejected` — never reported as applied — and the connection is marked **Credential
rejected** with a `system` audit entry, exactly as a sync would mark it. Replace the credential
or reconnect, then try again; a preview or write the provider accepts clears the state.

- **Bulk fixes** (one check across many repositories) run from a reviewed, frozen plan and are
  **off by default** for the beta (`HANGAR_BULK_WRITES=false`; planning still works):
  [remediation-bulk.md](remediation-bulk.md).
- **Coding agents** can read findings over MCP with an operator-issued, scoped, expiring token
  (off by default; switch it on at Providers → Agent access, or default it with
  `HANGAR_AGENT_ACCESS=true`) and fix repository-wide findings through a
  helper: [agent-mcp.md](agent-mcp.md), [agent-workflow.md](agent-workflow.md).

## Backup

Everything worth keeping is in the database plus `HANGAR_SECRET_KEY`. Backups are taken while
Hangar runs, with the scripts in `scripts/ops/` (they need a copy of this repository's
`scripts/ops/` directory on the host):

```bash
scripts/ops/backup.sh --container hangar --out-dir /srv/hangar-backups
```

Store the key **apart from** the backups: a backup is useless without its key, and a backup
stored with its key gives its reader every provider credential. Procedures — backup, verify,
restore, a drill on an isolated copy, recovery on a replacement host — are in
[operations/](operations/README.md) and are rehearsed on every pull request against the real
images. **SQLite only**: Postgres is experimental and none of these procedures covers it.

## Upgrade and rollback

Take a backup, note the image you run, start the new image with the same settings, key and
volume, and watch the migration log; Hangar writes its own pre-migration backup first and
migrates in one transaction. Going back is a restore of the pre-upgrade backup with the old
image; starting an old image on a newer database is refused. Step by step:
[operations/upgrade-rollback.md](operations/upgrade-rollback.md).

Upgrading an existing install to 0.5.0, the release with check applicability (spec 018), writes
one install-wide score-history entry naming the seven checks that now count only where they apply, so the score
changes it causes read as a rule change. Repositories show *awaiting the next sync* until their
facts are first read; nothing is assumed before that.

Upgrading an existing install to 0.5.1 (catalog version 3, migration `c6d2a8e4f1b7`) writes one
more such entry on an install with a stored policy: `secret_scanning` and `dep_review` now count
only on public repositories, so scores move for private repositories that were scored on them.
A snapshot stored before the upgrade reads *awaiting evaluation* until the repository's next
sync records whether it is public. The new `private_vulnerability_reporting` check starts in
preview and is scored nowhere until you accept it.

Upgrading from 0.5.1 to 0.5.2 changes no schema: 0.5.2 adds no migration, so the start logs
`schema.migrate.current`, takes no pre-migration backup and writes no score-history entry. A
GitHub App Hangar already holds is reused as before; the less collision-prone default App name
applies only when *Connect with GitHub* creates a new App.

Upgrading from 0.5.2 (or 0.5.1) to 0.5.3 migrates the database again: 0.5.3 adds migration
`a7d3e9b1c5f2`, an empty `install_settings` table, so the first start takes a pre-migration
backup and migrates; it writes no score-history entry. The table holds the **Agent access (MCP)**
switch on Providers → Agent access. An install where nobody uses the switch follows
`HANGAR_AGENT_ACCESS` exactly as before; once a choice is stored it wins over the variable, unless
`HANGAR_AGENT_ACCESS_LOCKED=true`. If a reverse proxy in front of Hangar relied on uvicorn's
`FORWARDED_ALLOW_IPS`, set `HANGAR_FORWARDED_ALLOW_IPS` instead: the old variable no longer has
any effect ([configuration](configuration.md)).

Upgrading from 0.5.3 to 0.5.4 changes no schema: 0.5.4 adds no migration (the head stays
`a7d3e9b1c5f2`), so the start logs `schema.migrate.current`, takes no pre-migration backup and
writes no score-history entry. 0.5.4 adds `HANGAR_AGENT_AUTH`, which defaults to `tokens`: an
install that does not set it issues and honours agent tokens exactly as before. Set it to
`platform` only when an authenticating platform (an MCP gateway or identity-aware proxy) in front
of Hangar owns agent identity; Hangar then issues no agent tokens, lists earlier ones as
suspended, accepts only `HANGAR_AGENT_SERVICE_TOKEN` on `/mcp` and `/api/v1/agent/`, and refuses
to start without it ([configuration](configuration.md)). The service token's scope can now be
stored on Providers → Agent access; until one is stored, `HANGAR_AGENT_SERVICE_TOKEN_VERIFY`
decides as before.

Read the CHANGELOG before upgrading: the 0.5.4 entries from 0.5.3; the 0.5.3 entries as well
from 0.5.2; the 0.5.2 entries as well from 0.5.1; the **Checks** entry of 0.5.1 as well from
0.5.0; the **Upgrade notes** of 0.5.0 as well from 0.4.0; and those of 0.4.0 as well from 0.3.11
(you can go straight from 0.3.11, 0.4.0, 0.5.0, 0.5.1 or 0.5.2 to 0.5.4). In 0.4.0 the
access-mode settings refuse configurations 0.3.11 accepted (for example
`HANGAR_FORWARD_AUTH=enabled` must become `HANGAR_ACCESS_MODE=forward-auth`, and forward-auth
now needs an allowed user and proxy trust).

## Uninstall

Removing Hangar means removing what it holds on your host **and** what it was granted at your
providers and IdP.

1. Optional: take a final backup if you may come back (see [Backup](#backup)). It contains
   encrypted credentials; destroy it later together with the key.
2. In Hangar, **Remove** each connection. For a GitHub App this uninstalls the installation; for
   the App's last connection Hangar forgets the keys and links you to the App's settings page.
3. At the provider:
   - **GitHub App**: Settings → Developer settings → GitHub Apps → your Hangar App →
     *Delete GitHub App* (Hangar cannot do this for you).
   - **Personal access tokens / Gitea tokens**: revoke them where you created them.
   - **Webhooks** you added by hand: delete them from each repository or organization.
   - **Open Hangar pull requests and `hangar/*` branches**: close and delete them if you do not
     want them; Hangar never deletes a branch.
4. At your IdP / proxy: delete the OIDC application, the forward-auth rule and the DNS name.
5. On the host:

   ```bash
   docker compose -f deploy/docker-compose.example.yml down --volumes   # container + volumes
   docker image rm ghcr.io/get2knowio/hangar:<version>
   ```

   `--volumes` deletes `hangar-data` (the database and its automatic pre-migration backups)
   and, if used, `hangar-postgres`. Use the Compose file you started with.
6. Delete `deploy/.env` and the key from your secret store, and any backups you no longer need.

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| The container exits immediately; the log names access settings | no `HANGAR_ACCESS_MODE`, or an incomplete mode | fix every variable the log lists; see [Authentication](#authentication) |
| `startup.database_unavailable` or `startup.migration_failed` | volume missing/read-only/full, a locked database, or a database from a newer Hangar | [failure-signals.md](operations/failure-signals.md): each event says what changed (nothing) and whether a retry is safe |
| Connections show **unreadable** credentials; live actions return 409 | `HANGAR_SECRET_KEY` changed or lost | restart with the right key; otherwise re-enter credentials ([operations](operations/README.md#without-the-key)) |
| Adding a connection fails with 409 | no usable `HANGAR_SECRET_KEY` | set one ([configuration](configuration.md#generate-and-rotate-the-credential-encryption-key)) and restart |
| Every page is 403 behind the proxy | identity header not trusted | check `HANGAR_TRUSTED_PROXY_SECRET`/`_CIDR` and the header name; the log records `auth.untrusted_peer` |
| Many checks read `unknown · missing permission` | the connection lacks a grant | grant what [checks.md](checks.md) lists for the check, then refresh |
| Repositories marked **stale**, or some never refresh | rotation or the quota reserve | see [Polling limits](#polling-limits) and the connection's freshness on **Providers & access** |
| Webhook deliveries fail with 503 / 401 | no webhook secret / wrong secret or path blocked by the proxy | [Webhook reachability](#webhook-reachability) |
| Connect with GitHub only offers your personal account | the App is private | `HANGAR_GITHUB_APP_PUBLIC=true` before connecting, or make the App public on GitHub |
| A "fix" button is missing | the connection is read-only or the platform lacks the setting | expected: the tier degrades ([Remediation tiers](#remediation-tiers)) |

When you ask for help, attach the output of `GET /api/v1/access` (it contains no secrets) and
the relevant `docker logs hangar` lines, redacted as described in [Getting help](#getting-help).

## Known limitations

The current list, each linked to its tracking issue or ledger claim, is
[known-limitations.md](known-limitations.md). The CHANGELOG's `[Unreleased]` section lists what
changed since 0.5.4.

## Getting help

| You have | Where it goes |
|---|---|
| A bug, a wrong result, a docs error | a [bug report](https://github.com/get2knowio/hangar/issues/new?template=bug_report.yml) (public) |
| An idea or a new check | a [feature request](https://github.com/get2knowio/hangar/issues/new?template=feature_request.yml) (public) |
| A vulnerability, a credential exposure, anything sensitive | **never a public issue**: follow [SECURITY.md](../SECURITY.md) |

Before posting anything public, remove tokens, private keys, webhook and client secrets,
session cookies, private repository and organization names, internal hostnames and IP
addresses, and personal data. `GET /api/v1/access` is secret-free by design; logs contain no
secrets but do contain repository names and identities.

## Fresh-host walkthrough (second-person check)

The constitution requires that a second person can stand Hangar up from the docs alone
(Principle V). This walkthrough is that test. It has **not been performed yet**; the ledger
records it as unverified (claims `SC-006`, `DOCS-OPERATOR-GUIDE`) until someone other than the
author runs it and records the result.

**Tester**: someone who has not worked on Hangar, using only the public repository (no private
instructions, no chat with the maintainer during the run).
**Host**: a fresh machine or VM with Docker Engine and Compose v2, nothing else of Hangar's.
**Provider**: a disposable GitHub organization or account with one or two disposable
repositories (never private or production data).

1. Start the clock. Open the repository's README; from it, find the quickstart and this guide.
2. Choose and pin an image as in [Install a pinned image](#install-a-pinned-image); record the
   reference used (tag and digest) and whether you had to build from source.
3. Start Hangar in `disabled` mode on loopback; open it; confirm the evaluation banner.
4. Switch to `oidc` or `forward-auth` per [Authentication](#authentication); confirm that a
   second identity is refused.
5. Connect the disposable GitHub account (read-only first); wait for the first sync; record the
   repositories and the score shown for one of them, and check one finding against the
   repository's real settings.
6. Make the connection writable; open one fix pull request; confirm the preview matched the
   pull request and that the audit log names you.
7. Take a backup; remove the connection; uninstall as in [Uninstall](#uninstall).
8. Stop the clock.

**Record** (in the owner-evidence issue, sanitized: no tokens, hostnames or private names):
the date, the commit or image digest, the host OS and Docker versions, each step's outcome
(done / blocked, with what was missing), every place the docs were wrong or silent, the total
time, and where you would report a bug versus a security problem. A run that needed private
instructions does not count.
