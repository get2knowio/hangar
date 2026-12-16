# Research: Accurate operator docs and support boundaries

All observations dated 2026-12-16 against `main` at `1e1858d` unless stated.

## Decision 1 — Document `main`, name the released version and what it lacks

- **Decision**: The docs describe the next release (`main`). The README names 0.3.11 as the
  newest published release, says it predates everything under `[Unreleased]` (notably the
  `HANGAR_ACCESS_MODE` selector), and links `README.md` at tag `v0.3.11` for its own setup.
- **Rationale**: `backend/pyproject.toml` and `frontend/package.json` are `0.3.11`; the
  CHANGELOG `[Unreleased]` section holds specs 003, 008-011. Writing for 0.3.11 would document
  settings `main` refuses.
- **Alternatives**: two parallel guides (rejected: drift); document only `main` silently
  (rejected: a reader pulling 0.3.11 hits refused settings).

## Decision 2 — Pin version + digest; never trust the aliases today

- **Decision**: Install guidance pins `ghcr.io/get2knowio/hangar:<version>@sha256:<index digest>`
  taken from the release record; the README says `latest`, `0` and `0.3` do not point at 0.3.11
  (ledger `REL-TAGS`: failed) and that 0.3.11 and earlier carry no signature or provenance
  (`docs/release/image-verification.md` § Assurances not provided).
- **Evidence**: ledger `[candidate]` `cand-2026-12-15`: `latest` → `sha256:4444…`, `0.3.11` →
  `sha256:fd57…`. The first gated release is owner action #216.

## Decision 3 — One operator entry point; configuration reference moves

- **Decision**: `docs/operator-guide.md` (topics + links), `docs/configuration.md` (the variable
  table and footnotes, moved verbatim then corrected), `docs/known-limitations.md`.
  CONTRIBUTING.md keeps development only and a short `Configuration` pointer so
  `deploy/docker-compose.example.yml`'s comment ("the configuration table in CONTRIBUTING.md")
  still leads somewhere until spec 014 updates it.
- **Test move**: `test_every_setting_is_in_the_contributing_table` reads `docs/configuration.md`
  with the identical rule (every setting in a `| \`HANGAR_…\`` row). Strictness unchanged.

## Decision 4 — Support classification is the ledger's, verbatim

- **Decision**: The support matrix in the operator guide is the ledger's `[[matrix]]` rows
  grouped by path, all `experimental` except GHEC data residency `deferred`; none supported.
  The beta scope is decision `DEC-2026-12-15`. Gitea → "experimental".
- **Rationale**: Principle VIII; rule L011 forbids `supported` without packaged/real evidence.

## Decision 5 — The unchanged-poll wording

- **Decision**: "Most reads are conditional (ETag); an unchanged repository costs about two
  quota-consuming requests per poll in the mocked measurement, ETags are held in memory, Gitea
  sends no conditional requests, and whether GitHub charges 304s is unverified (#225)." Link
  `docs/sync-cost.md`.
- **Evidence**: `docs/sync-cost.md` § Per-repository cost and § Still open; ledger
  README-ETAG-QUOTA missing_proof.

## Decision 6 — Security reporting reflects the observed repository state

- **Observed**: `GET /repos/get2knowio/hangar/private-vulnerability-reporting` →
  `{"enabled": false}` with an anonymous `curl` and with the session token.
  `has_discussions: false`. `security_and_analysis.secret_scanning.status: disabled`,
  push protection disabled. Topics `[]`.
- **Decision**: SECURITY.md states private reporting is the intended channel and is not enabled
  as of the observation date; fallback is a content-free "Security contact request" issue form
  (title + a checkbox confirming no details). The chooser's security link points at
  SECURITY.md (it always resolves), the discussions link is removed.
- **Owner decisions (not made here)**: enable private reporting; name who acknowledges within
  seven days. Both go in the one owner-evidence issue.

## Decision 7 — Supported-version policy

- **Decision**: Beta, pre-1.0. Fixes ship in a new release on the highest stable line; no
  backports; reproduce on the newest release; name the version or digest, not `latest`.

## Decision 8 — Link checker design

- **Decision**: `scripts/check_links.py`, standard library only. Collect tracked Markdown under
  the repository root (README, CONTRIBUTING, SECURITY, CHANGELOG, CLAUDE.md, `docs/**`,
  `deploy/**`, `.github/**`; `specs/**` and `frontend/node_modules` excluded — specs are design
  history with links to other revisions). Parse inline links `[text](target)` and reference
  definitions outside fenced code; skip `mailto:` and absolute URLs offline; resolve relative
  paths against the file's directory; compute GitHub anchors (lowercase; drop characters that
  are not letters, digits, spaces, hyphens or underscores; spaces → hyphens; duplicates `-1`,
  `-2`); also accept explicit `<a id>`/`<a name>` anchors. `--external` issues anonymous
  `HEAD` (falling back to `GET`) through the environment's proxy with no `Authorization`
  header and classifies `2xx/3xx` ok, `404/410` broken, `401/403/429` and network errors as
  "not checkable unauthenticated". The script must never read `GITHUB_TOKEN` (asserted by a
  test, like `release_ledger.py`).
- **Pending list**: `scripts/links_pending.txt`, lines `path  # owner`, accepted only while the
  path does not exist.
- **Alternatives**: lychee / markdown-link-check (rejected: new CI dependency and network in CI).

## Decision 9 — #62 review format

- See `contracts/controls-review.md`. Settings not readable with a repository-scoped token
  (Actions workflow-permission default, org 2FA, dependency graph, code-scanning analyses) are
  "not visible to this reviewer" and unverified, never inferred.

## Decision 10 — Screenshots

- **Decision**: Capture the current SPA served by the backend with `HANGAR_SEED_DEMO_DATA=true`
  using the locally installed Google Chrome through Playwright (`channel: "chrome"`), on ports
  8115 only; caption each as demo data. The prototype images under `docs/prototype/` are design
  history and are not shown as the product. If capture fails, file one issue and describe the
  screens in text.
