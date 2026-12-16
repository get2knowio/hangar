# Contributing to Hangar

This guide covers everything you need to **run, configure, develop, and deploy** Hangar.
For *what Hangar is and why* — the rationale, the check catalog, and the `.hangar.json`
override — start with the [README](README.md). For the governing principles that reviews
enforce, read the [constitution](.specify/memory/constitution.md); the working distillation
lives in [`CLAUDE.md`](CLAUDE.md).

- [Architecture](#architecture)
- [Prerequisites](#prerequisites)
- [Run it locally](#run-it-locally)
- [Developer commands](#developer-commands)
- [Configuration (environment / secrets)](#configuration-environment--secrets)
- [GitHub App setup](#github-app-setup)
- [Gitea setup](#gitea-setup)
- [Choosing an access mode](#choosing-an-access-mode)
- [Persistence: SQLite default, Postgres upgrade](#persistence-sqlite-default-postgres-upgrade)
- [Tests & CI](#tests--ci)
- [Spec-driven workflow](#spec-driven-workflow)

---

## Architecture

| Layer        | What it is | Where |
|--------------|-----------|-------|
| **Backend**  | Python 3.12 + FastAPI. Provider-neutral domain core, a `RepoProvider` interface (GitHub adapter via `githubkit`, GitHub App + webhooks), an APScheduler per-connection poller, SQLAlchemy + Alembic persistence, and Fernet credential encryption. Serves `/api/v1/*` and `/health`. | `backend/` (package `hangar`, entrypoint `hangar.main:app`) |
| **Frontend** | React + TypeScript + Vite SPA on shadcn/ui + Tailwind + TanStack Query. Types are generated from the OpenAPI contract (`gen:api`), so there are no hand-drifted types. Builds to `frontend/dist`. | `frontend/` |
| **Deploy**   | A single Docker Compose stack: the `hangar` app behind Traefik (`ForwardAuth` SSO, TLS), SQLite by default, optional Postgres profile, `homepage.*` + `hola-*` labels, internal bind. | `deploy/` |

The backend serves the API; the built SPA is served as static assets by the same process.
Access is gated by an explicitly chosen access mode: a forward-auth reverse proxy (Traefik +
Authentik reference, identity header trusted only from the proxy), Hangar's own OIDC login, or
`disabled` for a local evaluation (see [Choosing an access mode](#choosing-an-access-mode)).

The backend is strictly layered — `api → services → {domain, providers, persistence}` — and
`domain` knows nothing about any platform. The **provider seam** (`providers/base.py`,
the `RepoProvider` Protocol) is the *only* place platform-specific strings live; adding a
provider is a new adapter module plus one registry entry, and the core gets no new branch.
See [`CLAUDE.md`](CLAUDE.md) for the full module map and the invariants that keep it honest.

---

## Prerequisites

Either:

- **Docker** + **Docker Compose v2** (the quickest path), or
- **Local toolchains**: Python **3.12** and Node **20**.

For production-like runs you also want:

- A **GitHub App** (App id + private key + webhook secret) installed on the org/user you
  want to watch (least-privilege scopes — see below), and/or a **scoped Gitea token** for a
  self-hosted Gitea instance (see [Gitea setup](#gitea-setup)). At least one provider connection.
- A **reverse proxy doing forward-auth** (Traefik + Authentik reference) or an **OIDC identity
  provider**. For local dev you can skip both with `HANGAR_ACCESS_MODE=disabled`.

---

## Run it locally

Hangar is **fail-closed**: it refuses to start unless `HANGAR_ACCESS_MODE` is set. For
local work use `HANGAR_ACCESS_MODE=disabled` (no access control — you'll see a loud startup
warning and an in-app banner; fine on your own machine's loopback interface).

### Fastest: demo mode, no GitHub App needed

The quickest way to "fire it up and click around." `HANGAR_SEED_DEMO_DATA=true` loads the
prototype's sample fleet on first boot, so every screen is populated without configuring a
real provider. Run the backend and frontend in two terminals.

**Terminal 1 — backend** (from `backend/`):

```bash
cd backend
python -m venv .venv && source .venv/bin/activate      # first time only
pip install -e '.[dev]'                                # first time only

export HANGAR_ACCESS_MODE=disabled
export HANGAR_SEED_DEMO_DATA=true
export HANGAR_SECRET_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
uvicorn hangar.main:app --reload                       # API + /health on http://127.0.0.1:8000
```

**Terminal 2 — frontend** (from `frontend/`):

```bash
cd frontend
npm install            # first time only
npm run gen:api        # generate TS types from the OpenAPI contract (first time / after contract edits)
npm run dev            # SPA on http://127.0.0.1:5173, proxies /api -> :8000
```

Open **http://127.0.0.1:5173**. You should land on a populated overview; the scorecard,
repo detail, and providers screens all work against the seeded fleet. The SQLite db is
written to `backend/hangar.db` — delete it to reset (the seed reloads on next boot).

> Demo connections have no real credential, so remediations are *simulated* (no live PRs).
> To exercise real detection/remediation, add a real GitHub connection (see below) and run
> with `HANGAR_SEED_DEMO_DATA=false`.

### Whole app in one process (built SPA served by the backend)

Mirrors production wiring (one Uvicorn process serves the API **and** the built SPA) without
Docker:

```bash
cd frontend && npm install && npm run gen:api && npm run build   # produces frontend/dist
cd ../backend && pip install -e '.[dev]'
export HANGAR_ACCESS_MODE=disabled HANGAR_SEED_DEMO_DATA=true
export HANGAR_SECRET_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
export HANGAR_STATIC_DIR="$(pwd)/../frontend/dist"
uvicorn hangar.main:app                                          # full app on http://127.0.0.1:8000
```

### Run the published image (adopters)

The fastest way to try Hangar — pulls the prebuilt multi-arch image from GHCR
(`ghcr.io/get2knowio/hangar`), no source checkout or build required. Uses the
self-contained [`deploy/docker-compose.example.yml`](deploy/docker-compose.example.yml)
(no Traefik, no external network):

```bash
cp deploy/.env.example deploy/.env        # then edit deploy/.env (optional for a first look)
docker compose -f deploy/docker-compose.example.yml up -d
# open http://127.0.0.1:8000
```

It boots in `disabled` access mode, published on the host's loopback interface only — fine
for kicking the tyres locally. **Before exposing Hangar to a network, set
`HANGAR_ACCESS_MODE` to `forward-auth` or `oidc`** (`disabled` means no access control).
Every setting in `deploy/.env` reaches the container (the Compose files use `env_file`). Set `HANGAR_SECRET_KEY` (generate
it with the command [below](#generate-the-credential-encryption-key)) before adding a real
GitHub connection, and `HANGAR_SEED_DEMO_DATA=true` to explore with offline sample data.
Pin a release in production via `HANGAR_IMAGE=ghcr.io/get2knowio/hangar:0.1.0`. To add
Postgres, uncomment `HANGAR_POSTGRES_*` in `deploy/.env` and run with `--profile postgres`.

### Full container stack (Docker Compose, build from source)

Builds the SPA + backend into one image and runs it the way it deploys behind Traefik +
forward-auth (the homelab reference). One-time setup:

```bash
cp deploy/.env.example deploy/.env
# In deploy/.env set at minimum:
#   HANGAR_ACCESS_MODE=disabled          # already the .env.example value
#   HANGAR_SEED_DEMO_DATA=true            # for a populated demo; false for real connections
#   HANGAR_SECRET_KEY=<paste the output of the command below>
python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'

# The compose file attaches to a shared Traefik network named `proxy`. Create it once
# (harmless locally even without Traefik running):
docker network create proxy
```

Then:

```bash
docker compose -f deploy/docker-compose.yml up --build
```

The app is published on `127.0.0.1:8000` only (internal bind) — open
**http://127.0.0.1:8000**. Real external access is meant to come through Traefik + SSO;
the Traefik/`homepage`/`hola` labels in the compose file are inert until that proxy exists.
To use Postgres instead of SQLite:

```bash
# in deploy/.env: HANGAR_POSTGRES_HOST=postgres and HANGAR_POSTGRES_PASSWORD=hangar
docker compose -f deploy/docker-compose.yml --profile postgres up --build
```

---

## Developer commands

**Backend** (from `backend/`):

```bash
pip install -e '.[dev]'                   # install with dev tools
pytest                                    # full suite
pytest tests/integration/test_remediation_pr_first.py   # one file
pytest -k webhook_signature               # one test by name
ruff check src tests                      # lint
ruff format                               # format
mypy                                      # type-check (config targets the hangar package)
alembic upgrade head                      # apply migrations
alembic revision --autogenerate -m "..."  # new migration after model changes
```

**Frontend** (from `frontend/`):

```bash
npm install
npm run gen:api          # regenerate src/lib/api-types.ts from the OpenAPI contract
npm run dev              # SPA on :5173, proxies /api -> :8000
npm test                 # vitest (npm test -- -t "name" for one); npm run test:watch
npm run e2e              # Playwright
npm run lint             # eslint, zero-warnings
npm run build            # tsc --noEmit && vite build  (also the typecheck gate)
```

The **OpenAPI contract**
([`specs/001-fleet-control-plane/contracts/openapi.yaml`](specs/001-fleet-control-plane/contracts/openapi.yaml))
is the boundary between backend and frontend. Never hand-write frontend types — run
`npm run gen:api`. After changing any SQLAlchemy model, generate a migration with
`alembic revision --autogenerate`.

---

## Configuration (environment / secrets)

All settings use the `HANGAR_` prefix and are read from the environment (no in-app config
UI). Full list with comments lives in [`deploy/.env.example`](deploy/.env.example).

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
| `HANGAR_OIDC_REDIRECT_URL` | recommended (oidc) | derived | e.g. `https://hangar.<domain>/auth/callback`. Set it (or run uvicorn `--proxy-headers`) behind TLS. |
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
| `HANGAR_POSTGRES_HOST` | no | unset | Set to switch to Postgres (takes precedence over `HANGAR_DATABASE_URL`). |
| `HANGAR_POSTGRES_PASSWORD` | with `_HOST` | — | Postgres password; required when `HANGAR_POSTGRES_HOST` is set (fail-closed). |
| `HANGAR_POSTGRES_PORT` / `HANGAR_POSTGRES_DB` / `HANGAR_POSTGRES_USER` | no | `5432` / `hangar` / `hangar` | Remaining Postgres connection parts. |
| `HANGAR_POSTGRES_SSLMODE` | no | unset | libpq sslmode (`require`/`verify-full`/…), forwarded to asyncpg's `ssl` arg. |
| `HANGAR_DATABASE_URL` | no | `sqlite+aiosqlite:///./hangar.db` | Full SQLAlchemy URL escape hatch (used only when no `HANGAR_POSTGRES_HOST`). |
| `HANGAR_POLL_INTERVAL_SECONDS` | no | `300` | Per-connection poll ceiling (ETag/webhook-driven). |
| `HANGAR_STALE_AFTER_SECONDS` | no | `900` | Age after which a cached snapshot is flagged "stale" in the UI. |
| `HANGAR_SYNC_REPOS_PER_CYCLE` | no | `100` | Max repos interrogated per connection per poll cycle; larger connections rotate least recently attempted first. Raise it for fleets over ~100 repos per connection that should refresh every cycle (see [docs/sync-cost.md](docs/sync-cost.md)). |
| `HANGAR_DISCOVERY_MAX_REPOS` | no | `5000` | Repo-listing cap per connection; reaching it marks the listing partial (nothing is pruned). |
| `HANGAR_SYNC_QUOTA_SHARE` | no | `0.8` | Share of a connection's provider-reported hourly request quota the poller may spend. A cycle stops interrogating after `quota × share × poll interval ÷ 3600` quota-consuming requests (304s excluded) or once the provider reports `quota × (1 − share)` or fewer left; the rest is deferred. GitHub (5,000/h) at the defaults: ≤ ~333 per 5-minute cycle, ~4,000/h, 1,000 kept in reserve. Providers that report no quota (Gitea) are bounded by `HANGAR_SYNC_REPOS_PER_CYCLE` only. Per-repo cost and the arithmetic: [docs/sync-cost.md](docs/sync-cost.md). |
| `HANGAR_BULK_WRITES` | no | `false` | Bulk remediation (spec 011); off by default for the beta until a real-provider bulk run (#235) is recorded. `false` keeps planning a bulk run (read-only preview of every target) but refuses confirm/resume/retry (409 `bulk_writes_disabled`); single-repo remediation is unaffected. The beta fallback switch. See [docs/remediation-bulk.md](docs/remediation-bulk.md). |
| `HANGAR_BULK_CONCURRENCY` | no | `2` | Connections a bulk run works on in parallel (1–8). One target per connection at a time; a connection's remaining targets are deferred at half the poller's quota reserve. |
| `HANGAR_GITHUB_HTTP_TIMEOUT_SECONDS` | no | `30` | Per-request timeout for provider calls, so one hung request can't stall the poll cycle. |
| `HANGAR_GITHUB_MAX_CONCURRENCY` | no | `8` | Max concurrent provider sub-requests per repo interrogation (lower it if you hit GitHub's secondary rate limit). |
| `HANGAR_WEBHOOK_SECRET` | no | — | HMAC secret for inbound provider webhooks; webhooks are refused (fail-closed) when unset. |
| `HANGAR_AGENT_ACCESS` | no | `false` | Opt-in MCP agent channel (spec 008). When `true`, `/api/v1/agent/` accepts operator-issued, scoped, expiring agent tokens; refused otherwise. Opens no other path and weakens no gate. See `docs/agent-mcp.md`. |
| `HANGAR_AGENT_FIX_PR` | no | `false` | Agent fix PRs (spec 012). When `true` (with `HANGAR_AGENT_ACCESS`), an operator may issue a `fix:pr` agent token (explicit repository list, at most 30 days) whose agent can open a fix PR bound to the exact previewed change (`hangar_open_fix_pr`). Never a push, merge or settings write. Checked on every request. See `docs/agent-mcp.md`. |
| `HANGAR_AGENT_FIX_PR_PER_TOKEN_DAILY` | no | `10` | Agent fix-PR attempts per token per rolling 24 h (1-100). |
| `HANGAR_AGENT_FIX_PR_PER_REPO_HOURLY` | no | `3` | Agent fix-PR attempts per repository (per connection) per rolling hour, across all tokens (1-20). |
| `HANGAR_SEED_DEMO_DATA` | no | `false` | Load sample fixtures on first boot (offline demo). Production runs against real connections. |
| `HANGAR_ISOLATE_PROVIDERS` | no | `false` | Restore drill: live connections never contact their providers (sync, remediation, repo listing, GitHub App flow and connection removal are refused) and the poller does not start. Only restricts; an unreadable value refuses to start. See [docs/operations/recovery-drill.md](docs/operations/recovery-drill.md). |
| `HANGAR_STATIC_DIR` | no³ | — (image: `/app/static`) | Directory of the built SPA served at `/`. Set by the container image; don't override in a container. |
| `HANGAR_DOMAIN` | compose | `example.com` | Base domain for the Traefik router rule; used by `docker-compose.yml` only. |
| `HANGAR_IMAGE` | compose | `ghcr.io/get2knowio/hangar:latest` | Published image tag; used by `docker-compose.example.yml` only. |

¹ Exactly one access mode must be chosen with `HANGAR_ACCESS_MODE` (the deprecated
`HANGAR_FORWARD_AUTH` is read only when it is unset). If none is set, or the two disagree,
Hangar refuses to start (fail-closed, FR-029).
² `oidc` mode requires a dedicated session-signing secret; there is no fallback to
`HANGAR_SECRET_KEY`.
³ Required only when running the backend **outside** a container (it must point at the built
SPA, e.g. `frontend/dist`); the container image sets it for you.
⁴ forward-auth needs at least one of `HANGAR_TRUSTED_PROXY_SECRET` / `HANGAR_TRUSTED_PROXY_CIDR`.

### Generate the credential-encryption key

```bash
python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

Put the output in `HANGAR_SECRET_KEY`. To replace it, move the old value to
`HANGAR_SECRET_KEY_PREVIOUS`, put a new key in `HANGAR_SECRET_KEY`, and restart: every stored
secret (tokens, App keys, webhook and client secrets) is re-encrypted under the new key and
the log reports counts only. Remove the previous key once **Providers & access** shows no
unreadable credentials. A credential that neither key can read is shown as `unreadable`; it
is never used, simulated or replaced by an anonymous call — replace it from the connection.

Live and demo connections are separate: a connection must be created with a credential,
and the sample fixtures from `HANGAR_SEED_DEMO_DATA=true` are labeled **Demo**, are served
by the offline simulator only, and cannot be given a live credential.

---

## GitHub App setup

Hangar uses a **GitHub App** (not a personal token) so it can hold least-privilege,
per-connection scopes and receive webhooks.

### One-click: Connect with GitHub (recommended)

Open **Providers → Add connection → Connect with GitHub**. Hangar creates *your own*
GitHub App via the App-manifest flow, then sends you to GitHub's install screen to pick the
org and repos — no App ID, installation ID, or PEM to copy. It captures the credentials
automatically and starts watching the selected repos.

- Set **`HANGAR_BASE_URL`** to your instance's browser URL (e.g. `https://hangar.lan`). It's
  only used to build the manifest's callback URLs. These are **browser redirects** — GitHub
  never connects inbound — so a **LAN/VPN-only** Hangar works fine (no public ingress needed).
  When unset it's derived from the request.
- **GitHub Enterprise** is supported: in the dialog set **GitHub host** to your GHES instance
  (`https://ghe.example.com`) or GHEC data-residency tenant (`https://acme.ghe.com`). Hangar
  derives the right API host (`…/api/v3` for GHES, `api.<tenant>.ghe.com` for GHEC) and install
  URL automatically. github.com is the default.
- The App is created under your user; it requests write permissions so it can open fix PRs.
  Re-connecting another org reuses the same App. Webhooks ship **off**; the poller keeps
  snapshots fresh.
- **Installing on organizations:** a GitHub App is **private** by default, so GitHub's install
  screen offers only your personal account. To install it on your orgs (one Hangar connection
  per org), either set **`HANGAR_GITHUB_APP_PUBLIC=true`** *before* connecting so the App is
  registered public, or flip an already-created App to public under **GitHub → Settings →
  Developer settings → GitHub Apps → Hangar → Make this GitHub App public**. "Public" only means
  installable beyond your own account — it does **not** list the App on the Marketplace, and
  Hangar still holds the sole copy of its private key.
- **Removing a connection / retiring an App:** each connection row is one org. **Remove** on a
  row drops that connection and, for a GitHub App, uninstalls that org's installation on GitHub.
  Removing the App's **last** org additionally forgets its stored credentials and hands you a
  deep link to finish deleting the App on GitHub itself (there is no delete-App API, so that last
  click is manual). To re-provision an App as public, remove its last org here, then re-connect.

The manual paths below remain available (e.g. to reuse an App you already manage, or a PAT).

### Manual: bring your own App or token

1. Create a GitHub App (org or user settings → Developer settings → GitHub Apps).
2. Note the **App ID**, generate a **private key** (`.pem`), and set a **webhook secret**.
3. Set the webhook URL to `https://hangar.<your-domain>/api/v1/webhooks/<connection_id>`.
4. Grant **least-privilege** repository permissions for the remediations you intend to
   enable — e.g. *Contents: Read & write* (to open fix PRs), *Pull requests: Read & write*,
   *Administration / Repository settings: Read & write* only where settings-tier corrections
   are used, and read access to *Metadata*, *Actions*, *Dependabot* for detection. Subscribe
   to the repository / push / pull-request events you want to drive freshness.
5. **Install** the App on the org/user whose repos you want in the fleet, and note the
   **installation ID** (in the installation's settings URL).
6. Add the connection. Hangar mints short-lived installation tokens from the App key via
   `githubkit` (real GitHub App auth — no PAT). `POST /api/v1/providers` with:

   ```json
   {
     "provider_type": "github",
     "label": "gh:your-org",
     "scope": "org · N repos",
     "app_id": "123456",
     "installation_id": 7654321,
     "credential": "<contents of the .pem private key>",
     "writable": true
   }
   ```

   `credential` (the private-key PEM) is encrypted at rest with `HANGAR_SECRET_KEY`.
   Omit `writable` (or set `false`) for a read-only connection — write tiers are granted
   only when you opt in (least-privilege). Set `HANGAR_WEBHOOK_SECRET` to enable inbound
   webhooks (verified by HMAC; refused when unset).

Reads use conditional requests (`If-None-Match`/ETag), so a poll that finds nothing
changed costs no quota. Content changes are always delivered as pull requests; Hangar
never pushes or force-pushes.

**Dependency bots — Dependabot and Renovate.** Hangar recognizes both. Open PRs from
`dependabot[bot]` or `renovate[bot]` are counted as bot PRs (and labelled with their real
source in the repo's PR list), and the *Version updates configured* check passes for either
a Dependabot config (`.github/dependabot.yml`) or a Renovate config (`renovate.json`,
`.github/renovate.json`, `.renovaterc`, …). The *Update cooldown* check reads whichever is
present — Dependabot's `cooldown` block or Renovate's `minimumReleaseAge`.

## Gitea setup

Gitea is a first-class provider alongside GitHub. Because Gitea's REST API is
GitHub-shaped, the same 23-check catalog, scorecard, and PR-first remediation apply — the
adapter just talks to your self-hosted instance.

1. In Gitea, create a **scoped access token** (Settings → Applications → *Generate New
   Token*). Grant `read:repository` and `read:organization` for detection; add
   `write:repository` if you want Hangar to open fix PRs.
2. Open **Providers → Add connection → Provider: Gitea**. Enter your **instance URL**
   (e.g. `https://gitea.example.com`), the **owner** (org or user), and the **access
   token**. Tick **Writable** only if the token can write. Or `POST /api/v1/providers`:

   ```json
   {
     "provider_type": "gitea",
     "label": "gitea:your-org",
     "base_url": "https://gitea.example.com",
     "owner": "your-org",
     "credential": "<scoped access token>",
     "writable": true
   }
   ```

   `base_url` is the instance's browser URL; the adapter derives the API base
   (`{base_url}/api/v1`) and all deep-links/PR URLs from it. `credential` is encrypted at
   rest with `HANGAR_SECRET_KEY`. Remediation writes a **`renovate.json`** for the update-bot
   check (Gitea runs Renovate, not Dependabot).

**What reads as `unknown` on Gitea.** OSS Gitea has no equivalent for several GitHub
signals, so those checks honestly report `unknown` rather than a fabricated pass/fail:
Dependabot/vulnerability **alerts**, **secret scanning**, **code scanning (CodeQL)**, the
Actions **workflow-permissions** model, and **org-wide 2FA enforcement**. Everything else
(files, branch protection, workflows, releases, CI via commit status, pull requests) is
evaluated against live Gitea data.

**Webhooks (optional).** Point a Gitea repo/org webhook at
`https://hangar.<your-domain>/api/v1/webhooks/<connection_id>`, content type
`application/json`, with a **secret** matching `HANGAR_WEBHOOK_SECRET`. Gitea signs the body
with HMAC-SHA256 in the `X-Gitea-Signature` header (raw hex); Hangar verifies it and refuses
unsigned/forged deliveries (fail-closed). Without webhooks the poller keeps snapshots fresh.

---

## Choosing an access mode

Hangar gates access one of three ways, chosen with `HANGAR_ACCESS_MODE`. **Identity is
decoupled from your provider credentials** — Hangar never uses GitHub/Gitea as the login.
The current posture — mode, who may enter, which configured restrictions the mode ignores,
proxy trust, TLS and encryption-key status — is shown under **Providers & access** before you
connect a provider, and served (secret-free) at `GET /api/v1/access`, which is also the
diagnostic to attach to a support request.

| | `disabled` (evaluation) | `forward-auth` | `oidc` |
|---|---|---|---|
| Who may enter | everyone who can reach the port | `HANGAR_FORWARD_AUTH_ALLOWED_USER` (required) | `HANGAR_OIDC_ALLOWED_USERS` and/or `_GROUPS` (at least one required) |
| Audit actor | `HANGAR_OPERATOR` | the identity header value | `HANGAR_OIDC_USERNAME_CLAIM` (default `email`, else `sub`) |
| Proxy trust | — | `HANGAR_TRUSTED_PROXY_SECRET` (≥32 chars) and/or `HANGAR_TRUSTED_PROXY_CIDR` (required) | — |
| Logout / expiry | — | owned by the proxy/IdP session | `/auth/logout` clears the cookie; `HANGAR_SESSION_MAX_AGE_SECONDS`; every request re-checks expiry and the allowlist; rotating `HANGAR_SESSION_SECRET` signs everyone out |
| TLS | none (loopback) | at the proxy | at the proxy; IdP trust via the system store or `HANGAR_OIDC_CA_BUNDLE` (private CA) |
| Bind | loopback, or `HANGAR_ALLOW_PUBLIC_BIND=true` behind a loopback-only publish | private network; public needs `HANGAR_ALLOW_PUBLIC_BIND` | same |

**Legacy selector.** `HANGAR_FORWARD_AUTH` (`enabled` → forward-auth, `disabled` → disabled) is
deprecated and read only when `HANGAR_ACCESS_MODE` is unset or empty. If both are set and
agree, Hangar starts with a deprecation warning; if they disagree it refuses to start
(ambiguous). An unrecognized legacy value also refuses.

**Refused at startup** (every problem is named at once): no mode; ambiguous selectors;
forward-auth without an allowed user or without proxy trust, a `0.0.0.0/0` CIDR, or a proxy
secret under 32 characters; oidc without issuer/client id/client secret, without an
allowlist, without a dedicated `HANGAR_SESSION_SECRET` (≥32 characters, different from
`HANGAR_SECRET_KEY`), with a missing CA bundle, or with an `http://` redirect URL while
cookies are Secure; an unusable `HANGAR_SECRET_KEY`; `disabled` on a non-loopback bind (or any
mode on a public bind) without `HANGAR_ALLOW_PUBLIC_BIND`. **Warned**: evaluation mode, the
legacy selector, an acknowledged public bind, a trusted CIDR broader than /24 with no proxy
secret (the Docker bridge gateway sits inside `172.16.0.0/12`), restrictions the active mode
ignores, disabled IdP TLS verification, a derived (non-Fernet) key.

**The bind gate checks the real bind.** `python -m hangar` (what the image runs) binds exactly
`HANGAR_HOST:HANGAR_PORT`. The image sets `HANGAR_HOST=0.0.0.0` inside its own network
namespace, so the Compose files set `HANGAR_ALLOW_PUBLIC_BIND=true` and publish the port on
`127.0.0.1` only. A wildcard bind counts as public only when one of the interfaces it covers
has a public address, or when they cannot be read (Linux `/proc/net`): in a container on a
bridge network they are loopback and a private address, so `forward-auth` and `oidc` start
there without the opt-in (this is how Hola runs Hangar). `disabled` still needs it, because
`disabled` is loopback-only. Run with `--network host` on a machine with a public address and
Hangar refuses to start without it.

### OIDC login

Use `HANGAR_ACCESS_MODE=oidc` when you want Hangar to handle login itself (no forward-auth
proxy). Hangar is a confidential OpenID Connect client (Authorization Code + PKCE) against
your own IdP — Authentik, Keycloak, etc. — and keeps the session in a signed, httpOnly cookie.

1. At your IdP, register Hangar as a **confidential** application; redirect URI
   `https://hangar.<domain>/auth/callback`. Note the issuer URL, client id, and client secret.
2. Set `HANGAR_ACCESS_MODE=oidc`, `HANGAR_OIDC_ISSUER`, `HANGAR_OIDC_CLIENT_ID`,
   `HANGAR_OIDC_CLIENT_SECRET`, a dedicated `HANGAR_SESSION_SECRET`, and — behind a TLS proxy —
   `HANGAR_OIDC_REDIRECT_URL`.
3. Restrict who may sign in with `HANGAR_OIDC_ALLOWED_USERS` and/or
   `HANGAR_OIDC_ALLOWED_GROUPS` (required; claim name `HANGAR_OIDC_GROUPS_CLAIM`).
4. For an IdP behind a private CA, mount its PEM bundle and set `HANGAR_OIDC_CA_BUNDLE`.
   `HANGAR_OIDC_VERIFY_SSL=false` is a last-resort local escape hatch and warns loudly.

OIDC still wants **TLS at the proxy**, but does **not** need a Traefik `ForwardAuth`
middleware — Hangar is the auth gate. The SPA shows a sign-in screen until you authenticate;
the sidebar gets a **Sign out** control (set `HANGAR_OIDC_POST_LOGOUT_REDIRECT_URL` to also end
the IdP session). For local http dev set `HANGAR_SESSION_COOKIE_SECURE=false`.

### Forward-auth / Traefik notes

Hangar is meant to run behind a reverse proxy that authenticates the user and injects an
identity header. The reference is **Traefik + Authentik**:

- Set `HANGAR_ACCESS_MODE=forward-auth` and attach Traefik's forward-auth middleware to the
  Hangar router (see the commented label block in
  [`deploy/docker-compose.yml`](deploy/docker-compose.yml)).
- Hangar reads the username from `HANGAR_FORWARD_AUTH_USER_HEADER` (Authentik:
  `X-authentik-username`) and admits only `HANGAR_FORWARD_AUTH_ALLOWED_USER`.
- The header is trusted **only** when the request carries `HANGAR_TRUSTED_PROXY_SECRET` as
  `X-Hangar-Proxy-Secret` (preferred; add it with a Traefik `headers.customRequestHeaders`
  middleware) and/or comes from `HANGAR_TRUSTED_PROXY_CIDR`. Use the proxy network's own
  subnet, not `172.16.0.0/12`: that range contains the Docker bridge gateway, so a process on
  the host reaching the published port would otherwise be trusted. A forged header sent
  directly to the app is rejected.
- Logout and session expiry belong to the proxy/IdP: signing out there ends access here on
  the next request.

You'll need a Traefik `proxy` network and an `authentik@docker` middleware already running;
create the shared network once with `docker network create proxy`.

### Packaged acceptance

`deploy/acceptance/run.sh` exercises a built image end to end (refused starts, intended vs
second identity, forged header, protected changes, secret scan, database plaintext scan). It
needs Docker; see [`deploy/acceptance/README.md`](deploy/acceptance/README.md).

---

## Persistence: SQLite default, Postgres upgrade

- **SQLite** is the zero-ops default. In Docker the DB lives on the `hangar-data` named
  volume at `/data/hangar.db`.
- **Postgres** is a documented, non-default upgrade path. Run the optional `postgres`
  compose profile and set the discrete vars in `deploy/.env`: `HANGAR_POSTGRES_HOST=postgres`
  plus `HANGAR_POSTGRES_PASSWORD` (the `_PORT`/`_DB`/`_USER` parts default to the bundled
  service). Setting `HANGAR_POSTGRES_HOST` switches Hangar to Postgres and **takes precedence
  over** `HANGAR_DATABASE_URL` (which is why the image's SQLite default doesn't get in the
  way). `HANGAR_DATABASE_URL` remains a full-URL escape hatch for non-standard setups. The
  `asyncpg` driver ships in the image, so no rebuild is needed; the same SQLAlchemy models and
  Alembic migrations target both engines. (For local Postgres testing outside Docker, install
  the driver with `pip install -e '.[dev,postgres]'`.)
- **Backup, upgrade and recovery** are an operator runbook in
  [`docs/operations/`](docs/operations/README.md): the persistent-state inventory, consistent
  backups (`scripts/ops/backup.sh`), restore, upgrade from the last release, rollback, the
  drill isolation switch and the startup failure signals. They are rehearsed on every PR by the
  `Upgrade & recovery rehearsal` job (`scripts/ops/rehearse.py`). Postgres is not covered: it
  is unrehearsed and not claimed.

---

## Tests & CI

```bash
cd backend && pytest        # provider-contract, remediation idempotency/PR-not-push,
                            # auth-mode (fail-closed/header-trust), check-evaluation suites
cd frontend && npm test     # Vitest units
cd frontend && npm run lint && npm run build
```

CI runs the same checks on every push/PR — see
[`.github/workflows/ci.yml`](.github/workflows/ci.yml). **Every defect fixed in review lands
with a regression test** (constitution): the required suites cover the `RepoProvider`
contract, remediation idempotency / PR-not-push, forward-auth modes, check evaluation,
cross-connection isolation, and the conditional-request / 304 path.

---

## Spec-driven workflow

This repo uses [Spec Kit](https://github.com/github/spec-kit). Feature design lives under
[`specs/001-fleet-control-plane/`](specs/001-fleet-control-plane/); the `/speckit-*` commands
drive constitution → spec → plan → tasks → implement, and git auto-commit hooks are
configured in `.specify/extensions.yml`. Before writing code, read:

- [spec](specs/001-fleet-control-plane/spec.md) ·
  [plan](specs/001-fleet-control-plane/plan.md) ·
  [research](specs/001-fleet-control-plane/research.md) ·
  [data model](specs/001-fleet-control-plane/data-model.md)
- The [OpenAPI](specs/001-fleet-control-plane/contracts/openapi.yaml) and
  [UI](specs/001-fleet-control-plane/contracts/ui-spec.md) contracts
- The [constitution](.specify/memory/constitution.md) — its principles are **gates**, not
  aspirations — and the working distillation in [`CLAUDE.md`](CLAUDE.md).
