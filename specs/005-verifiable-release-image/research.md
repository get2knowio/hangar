# Research: Verifiable Release Image

Observations dated 2026-12-15 at main `0f173cd`. Anchors verified directly in the worktree (no subagent was available in this run; see the PR body).

## Verified anchors

| Anchor | Observed |
|---|---|
| `.github/workflows/release.yml:6-13` | `on: push: tags: ["v*"]` **and** `release: types: [published]` |
| `.github/workflows/release.yml:15-17` | `concurrency: group: release-${{ github.ref }}`, `cancel-in-progress: false` (per-ref, never serializes across versions) |
| `.github/workflows/release.yml:44-50` | metadata-action tags `{{version}}`, `{{major}}.{{minor}}`, `{{major}}`, `latest` enabled when `!contains(github.ref_name, '-')` |
| `.github/workflows/release.yml:52-63` | `platforms: linux/amd64,linux/arm64`, `push: true`, no gate job, no SBOM/provenance/sign |
| `.github/workflows/ci.yml` | Jobs `Backend` (`pip install -e '.[dev]'`, ruff, mypy, pytest) and `Frontend` (`npm ci`, lint, build, test). No image build, no Playwright, no `ruff check ../scripts`, no gen:api drift check |
| `deploy/Dockerfile:22,39` | `FROM node:26-slim`, `FROM python:3.14-slim` (tags, no digests) |
| `deploy/Dockerfile:28-30,33-34` | `npm ci` if lock else `npm install`; `npm run build` only if package.json; `mkdir -p /frontend/dist` empty fallback |
| `deploy/Dockerfile:59-61` | `pip install "./backend[postgres]"`: fresh resolution, `uv.lock` ignored |
| `backend/uv.lock` | 62 packages; `uv lock --check` passes; `uv export --locked --no-dev --no-emit-project --extra postgres` yields 48 hashed pins |
| `backend/src/hangar/__init__.py:3`, `main.py:83` | `__version__ = "0.1.0"`, `FastAPI(version="0.1.0")`; `pyproject.toml` and `frontend/package.json` say `0.3.11` |
| `frontend/vite.config.ts:7-10,16` | `__APP_VERSION__` baked from `package.json`; rendered in `Sidebar.tsx:150` as `Hangar v{version}` |
| `frontend/vite.config.ts:31` | vitest includes only `tests/unit/**`; a Playwright spec under `tests/packaged/` is not picked up by vitest. `tsconfig.json` includes `tests`, so tsc type-checks it |
| `backend/src/hangar/config.py:138,277-283,376-382` | The public-bind gate reads `settings.host` (default `127.0.0.1`), not uvicorn's `--host 0.0.0.0`, so the container starts with only `HANGAR_ACCESS_MODE=disabled` |
| `backend/src/hangar/persistence/db.py:147-155,217-267` | Migrations apply on startup; `_alembic_config()` pins `script_location` to the packaged `hangar/migrations` |
| `backend/src/hangar/auth/forward_auth.py:40` | `/health`, `/api/v1/health`, `/openapi.json` are public paths |
| `backend/src/hangar/main.py:118-120,122` | Root `/health` and `/api/v1/webhooks/{connection_id}` are registered outside the contract |
| `backend/src/hangar/providers/github/app_flow.py:144,170,254` | `/providers/github/app/{new,created,installed}` are `include_in_schema=False` but are in the contract |
| `frontend/src/screens/Overview.tsx:34,63`, `Catalog.tsx:23` | Empty fleet renders "No repositories yet"; `/catalog` renders "Check catalog & policy" with catalog data from the API |
| `backend/src/hangar/api/catalog.py:66-86` | `PATCH /api/v1/policy` persists `{check_id, enabled}`: a real write the smoke can use to prove data survives a restart |
| Contract vs app | Contract operations (prefixed `/api/v1`, except `/auth/*` which is served at the root, `frontend/src/lib/api.ts:99`) all exist in the app; app-only operations are `POST /api/v1/webhooks/{connection_id}` and the OIDC redirects `GET /auth/login`, `GET /auth/callback`. FastAPI 0.168 nests included routers (`_IncludedRouter`), so the test walks them and cross-checks the walk against `app.openapi()` |
| Base image digests (Docker Hub API, 2026-12-15) | `node:26-slim` → `sha256:d1bc497dd8ceb2b022365a924f667bca16d1cfe64079911ede70f426a8346818`; `python:3.14-slim` → `sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e` |
| uv image (GHCR, anonymous) | `ghcr.io/astral-sh/uv:0.11.32` → `sha256:df4cae8f3a96d175e2e5f992e597550000edbe78fdc2594d5cd8de1a217f504c` |

## Decisions

### R1 — Single trigger: tag push
- **Decision**: `on: push: tags: ["v*"]` plus `workflow_dispatch` (rehearsal only). `release: published` removed. The workflow creates the GitHub Release.
- **Rationale**: Two triggers per version doubled the runs that raced for the aliases (#202). PR #152 also creates the Release from the tag push.
- **Alternatives**: Release-published only (a Release created by hand before checks would announce an unchecked version); both with dedup (still two writers).

### R2 — Reviewed commit = reachable from main
- **Decision**: `git merge-base --is-ancestor $GITHUB_SHA origin/main` in `prepare`; fail otherwise. Rehearsals report but do not require it.
- **Rationale**: Branch protection makes main the reviewed line.

### R3 — Build once, candidate by unique tag, everything by digest
- **Decision**: One `docker/build-push-action` run per release, multi-platform, pushed as `ghcr.io/<repo>:candidate-<sha12>-<run_id>-<run_attempt>`. Its index digest (step output) is threaded to every later job. Per-platform digests are read from the index.
- **Rationale**: A unique tag cannot be overwritten by another run (FR-004). Tags are a well-trodden path; push-by-digest for a multi-platform build is less proven and untestable here.
- **Alternatives**: Native per-arch builds merged with `imagetools create` (merge step may alter attestations/digest; more moving parts).

### R4 — Gates reuse CI via `workflow_call`
- **Decision**: `ci.yml` gains `on: workflow_call`; release's `checks` job is `uses: ./.github/workflows/ci.yml`. CI concurrency group becomes `ci-${{ github.workflow }}-${{ github.ref }}` so a called run never shares a group with a PR run.
- **Rationale**: FR-005 "shared, not copied". Survives #152 (its jobs become mise tasks; the call still works).

### R5 — Alias rule: convergent highest-wins over every line
- **Decision**: After writing the version tag, list all registry tags; stable versions are tags matching `^\d+\.\d+\.\d+$`. For `latest`, every `MAJOR` and every `MAJOR.MINOR` present among them, target = highest stable version in that line; write the alias only when its current digest differs from the target's. Prereleases never affect aliases but are still promoted under their own tag.
- **Rationale**: Run order no longer matters; any later promotion heals stale aliases, including `0.3` after a `0.4.0` release (which a "touch only my own lines" rule would leave stale).
- **Serialization**: `publish` uses job-level `concurrency: { group: ghcr-promotion, cancel-in-progress: false }`. GitHub keeps at most one pending job per group, so in a burst an intermediate pending publish may be cancelled: it shows as cancelled and is re-run; re-running is idempotent (R6).

### R6 — Immutable version tags and idempotent retries
- **Decision**: Plan states `create` (absent), `noop` (same digest) or `conflict` (other digest → fail). Retag copies the exact manifest bytes (`GET` by digest, `PUT` to tag with the same media type), then re-reads and compares digests.
- **Rationale**: FR-013 and "a later rebuild never silently replaces the tested artifact".

### R7 — Packaged smoke on native runners, anonymously
- **Decision**: `scripts/release/smoke_image.sh` runs on `ubuntu-24.04` and `ubuntu-24.04-arm` (from `deploy/platforms.json`). Pull uses an empty `DOCKER_CONFIG` so no credential can be used. Steps: platform match (image and host), fresh-volume start (`HANGAR_ACCESS_MODE=disabled`, loopback publish), migration state equals packaged heads, `/health`, API-reported version, Playwright UI load, policy write, restart, re-check all. Optional `--previous` initialises the volume with the previous `latest` digest first.
- **Rationale**: FR-008. Emulated runs prove nothing about arm64 hardware.

### R8 — Signing and attestations
- **Decision**: BuildKit `sbom: true` and `provenance: mode=max` on the build (in-index, anonymous to inspect). At promotion: `cosign sign --yes <repo>@<digest>` (keyless, Fulcio identity = release workflow at the tag ref) and `actions/attest-build-provenance` with `push-to-registry: true`. `verify-signature` runs `cosign verify` with the exact identity on each platform runner before `publish`.
- **Rationale**: FR-014; no stored keys. The SBOM is attached but not separately signed (listed under assurances not provided).

### R9 — Vulnerability gate: grype via `anchore/scan-action`
- **Decision**: Per platform runner, `severity-cutoff: high`, `only-fixed: true`, `fail-build: true`, JSON report uploaded. `docs/release/vulnerability-triage.toml` is the triage source; `vuln_triage.py check` validates it (id, statement, owner, recorded, expires ≤ recorded + 90 days, not expired) and `grype-config` renders `.grype.yaml` ignore rules for live entries only.
- **Rationale**: FR-010. TOML keeps the source stdlib-checkable; grype reads `.grype.yaml` from the working directory.
- **Alternatives**: Trivy (its GitHub Action had a tag-hijack incident; SHA-pinning mitigates, but grype avoids the question).

### R10 — Locked inputs
- **Decision**: CI: `uv export --locked --all-extras --no-emit-project` → `pip install --require-hashes` → `pip install --no-deps -e .`. Image: a build-platform `backend-deps` stage runs `uv export --locked --no-dev --no-emit-project --extra postgres` and `uv build --wheel`; the runtime stage installs the hashed requirements and then the wheel with `--no-deps`. Frontend: `npm ci` from `package-lock.json` in both. Bases and uv pinned by digest; Dependabot's docker ecosystem already watches `/deploy` and updates digests.
- **Rationale**: FR-009. `--locked` fails when the lock is stale instead of re-resolving.
- **Known gap**: the wheel's build backend (hatchling) is resolved at build time, unpinned. Listed as an assurance not provided.

### R11 — Contract consistency
- **Decision**: CI frontend step `npm run gen:api && git diff --exit-code -- src/lib/api-types.ts`; backend test comparing contract operations (with the `servers` prefix `/api/v1`) against all app routes (including `include_in_schema=False`), with a three-item reasoned exception list.
- **Rationale**: FR-006; the generator matches today, so the gate starts green.

### R12 — Version consistency
- **Decision**: `hangar.__version__ = importlib.metadata.version("hangar")` (same as #152); `FastAPI(version=__version__)`. `promotion.py check-versions` compares tag ↔ `pyproject` (skipped when `version` is dynamic) ↔ `package.json`. The smoke compares `/openapi.json` `info.version` (PEP 440 normalized) and the sidebar `Hangar v<version>`.

## Reconciliation with PR #152

See spec.md § Reconciliation. Conflict points (text or behavior): `release.yml` trigger, concurrency, test gate, `latest` rule and GitHub Release job; `ci.yml` job layout; `deploy/Dockerfile` wheel stage; `backend/src/hangar/__init__.py`. Compatible: prerelease forms, dynamic versioning (static check skipped, running-image check kept), `.dockerignore`, dependency groups.
