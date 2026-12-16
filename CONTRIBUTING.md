# Contributing to Hangar

This guide is for **developing** Hangar: the architecture, a local development setup, the
developer commands, tests and CI, and the spec-driven workflow. To **run** Hangar — install a
pinned image, choose an access mode, connect providers, back up, upgrade, uninstall — use the
[operator guide](docs/operator-guide.md) and the [configuration reference](docs/configuration.md).
For *what Hangar is and why*, start with the [README](README.md). For the governing principles
that reviews enforce, read the [constitution](.specify/memory/constitution.md); the working
distillation lives in [`CLAUDE.md`](CLAUDE.md).

- [Architecture](#architecture)
- [Prerequisites](#prerequisites)
- [Run it locally](#run-it-locally)
- [Developer commands](#developer-commands)
- [Configuration](#configuration)
- [Tests & CI](#tests--ci)
- [Documentation changes](#documentation-changes)
- [Spec-driven workflow](#spec-driven-workflow)
- [Reporting problems](#reporting-problems)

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
`disabled` for a local evaluation (see the operator guide's
[Authentication](docs/operator-guide.md#authentication)).

The backend is strictly layered — `api → services → {domain, providers, persistence}` — and
`domain` knows nothing about any platform. The **provider seam** (`providers/base.py`,
the `RepoProvider` Protocol) is the *only* place platform-specific strings live; adding a
provider is a new adapter module plus one registry entry, and the core gets no new branch.
See [`CLAUDE.md`](CLAUDE.md) for the full module map and the invariants that keep it honest.

---

## Prerequisites

- **Local toolchains**: Python **3.12** or newer and Node **20** or newer (CI uses Python 3.14
  and Node 26), and/or
- **Docker** + **Docker Compose v2** to build and run the image from source.

You need no provider account for development: demo mode serves an offline sample fleet. To
exercise a real provider, use a disposable GitHub account or organization and see the
[operator guide](docs/operator-guide.md#connect-a-provider-and-grant-permissions).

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
> To exercise real detection/remediation, add a real GitHub connection
> ([operator guide](docs/operator-guide.md#connect-a-provider-and-grant-permissions)) and run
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

### Build and run the image from source (Docker Compose)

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

## Configuration

Every setting is a `HANGAR_*` environment variable. The complete table, with defaults and the
key-generation and rotation procedure, is the [configuration reference](docs/configuration.md);
the commented example file is [`deploy/.env.example`](deploy/.env.example). A test fails when a
setting the application reads is missing from either (`backend/tests/unit/test_settings_trace.py`),
so adding a setting means documenting it in both.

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

## Documentation changes

- Operator-facing facts live in `docs/` (entry point: [`docs/operator-guide.md`](docs/operator-guide.md));
  development facts live here. State each fact once and link to it.
- Every claim the README makes about what Hangar does is tracked in the release ledger
  ([`docs/release/README.md`](docs/release/README.md)); a new README `##` section fails
  `backend/tests/unit/test_release_ledger.py` until it is classified there.
- Links and anchors are checked offline on every pull request
  (`backend/tests/unit/test_doc_links.py`). Run the checker yourself with
  `python scripts/check_links.py`; add `--external` to fetch absolute links anonymously (no
  token is read). A link to a document another in-flight spec will add is declared in
  `scripts/links_pending.txt` with its owner.
- `docs/checks.md` and `docs/release/LEDGER.md` are generated: regenerate them with
  `python scripts/check_inventory.py render --write` and
  `python scripts/release_ledger.py render --write`.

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

---

## Reporting problems

Bugs and feature requests go through the
[issue forms](https://github.com/get2knowio/hangar/issues/new/choose). Security problems never
go in a public issue: see [SECURITY.md](SECURITY.md).
