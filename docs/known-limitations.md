# Known limitations

What Hangar does not do, or has not proven, as of the next release (`main`). Each item links
the issue or release-ledger claim that tracks it; when an item is resolved it is removed here
and the change is listed in the [CHANGELOG](../CHANGELOG.md). The ledger
([LEDGER.md](release/LEDGER.md)) is the authority on what is proven; this page is the reader's
summary of it.

Last reviewed: 2026-12-16, against `main` at `1e1858d`.

## Releases and images

- **No release carries the features in these docs yet.** The newest published release is
  0.3.11 (2026-07-07); everything under `[Unreleased]` in the CHANGELOG, including the
  access-mode settings, ships in the next release. The first release through the gated
  pipeline is an owner action:
  [#216](https://github.com/get2knowio/hangar/issues/216).
- **The `latest`, `0` and `0.3` tags do not point at 0.3.11** (ledger `REL-TAGS`, failed). Pin a
  version and digest.
- **0.3.11 and earlier are unsigned** and have no provenance or release record
  ([image-verification.md](release/image-verification.md#assurances-not-provided)).
- **The version shown in the UI** is the package version, so a build from `main` reports
  `0.3.11` until the next release is cut.

## Evidence

- **Nothing has been run against a real provider.** Detection, remediation, verification and
  sync cost are proven against simulated GitHub and Gitea only:
  [#225](https://github.com/get2knowio/hangar/issues/225) (freshness and sync cost),
  [#233](https://github.com/get2knowio/hangar/issues/233) (verified remediation),
  [#212](https://github.com/get2knowio/hangar/issues/212) (unknown reasons, `.hangar.json`,
  upgrade), [#235](https://github.com/get2knowio/hangar/issues/235) (bulk).
- **The access boundary has not been run against a real proxy and IdP**
  ([#209](https://github.com/get2knowio/hangar/issues/209)).
- **No one other than the authors has followed the docs from an empty host** (ledger `SC-006`,
  `DOCS-OPERATOR-GUIDE`; the procedure is the
  [fresh-host walkthrough](operator-guide.md#fresh-host-walkthrough-second-person-check)).
- **Recovery on a real replacement host** is rehearsed in CI only
  ([#223](https://github.com/get2knowio/hangar/issues/223)).

## Providers

- **Gitea is experimental**: no conditional requests (every poll re-reads), no rate-limit
  reporting (bounded only by `HANGAR_SYNC_REPOS_PER_CYCLE`), several signals unavailable on the
  platform (reported `unknown`), and no real Gitea version run (ledger `README-GITEA`).
- **GitHub PATs and GitHub Enterprise Server are experimental**; **GitHub Enterprise Cloud with
  data residency is deferred** (ledger support matrix).
- **Provider-side credential revocation** is not shown as a connection state yet
  ([#210](https://github.com/get2knowio/hangar/issues/210)).
- **Dependency graph**: Hangar does not read whether it is enabled; `dep_review` passes on the
  workflow's presence ([#110](https://github.com/get2knowio/hangar/issues/110)).

## Sync and quota

- **An unchanged poll is not free**: about two quota-consuming requests per unchanged GitHub
  repository in the mocked measurement; ETags are kept in memory (a restart pays a full read);
  whether GitHub charges 304s is unmeasured ([sync-cost.md](sync-cost.md),
  [#225](https://github.com/get2knowio/hangar/issues/225)).
- **Large connections rotate**: above about 100 repositories per connection, some repositories
  are refreshed every few cycles and may show as stale at the defaults.

## Deployment

- **SQLite only.** Postgres is experimental: never executed in tests or CI, and the backup,
  upgrade and recovery procedures do not cover it.
- **arm64 is experimental** for the beta, although the image is smoke-tested on a native arm64
  runner.
- **Single operator.** There are no roles and no multi-user permissions.
- **The sidebar footer says "fail-closed behind Traefik" in every mode but `oidc`**, including
  `disabled`, where nothing is authenticated. Trust the `Access:` line above it, not the
  caption ([#240](https://github.com/get2knowio/hangar/issues/240)).
- **The SPA loads fonts from Google Fonts** in the operator's browser
  ([data sent](operator-guide.md#data-stored-and-data-sent)).

## Remediation

- **Bulk writes are off by default** (`HANGAR_BULK_WRITES=false`) until a real-provider bulk run
  is recorded ([#235](https://github.com/get2knowio/hangar/issues/235)).
- **The agent write tool is not available**: agents read over MCP and fix through the helper
  workflow; an approval-bound agent fix-PR tool is
  [#220](https://github.com/get2knowio/hangar/issues/220).
- **Hangar never deletes a branch**: closed or merged `hangar/*` review branches stay until you
  delete them.

## Project

- **Private vulnerability reporting is not enabled** on the repository as of 2026-12-16;
  [SECURITY.md](../SECURITY.md) gives the interim route.
- **Nobody has been named to meet the seven-day acknowledgment target** in SECURITY.md (an open
  owner decision; ledger `SECURITY-ACK`).
