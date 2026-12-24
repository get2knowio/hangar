# Known limitations

What Hangar does not do, or has not proven, as of `main` (newest release: 0.5.1). Each item links
the issue or release-ledger claim that tracks it; when an item is resolved it is removed here
and the change is listed in the [CHANGELOG](../CHANGELOG.md). The ledger
([LEDGER.md](release/LEDGER.md)) is the authority on what is proven; this page is the reader's
summary of it.

Last reviewed: 2026-12-16, against `main` at `1e1858d`.

## Releases and images

- **The newest published release is 0.5.1** (2026-12-24),
  `ghcr.io/get2knowio/hangar:0.5.1@sha256:1ff0ebd2b95aae85a1fbfffcdb9f52bde52a4bfce2e594d77a13a5022fd490b1`. Anything under `[Unreleased]` in the
  CHANGELOG is on `main` only.
- **Moving tags follow the highest release of their line** — `latest`, `0` and `0.5` point at
  0.5.1, `0.4` at 0.4.0, `0.3` at 0.3.11 (ledger `REL-TAGS`) — but they move under you, so still
  pin a version and digest. The publishes of 0.5.0 and 0.5.1 each reached that state on their
  first attempt, 0.5.1's moving an existing line alias (`0.5`) for the first time
  (`REL-PROMOTION-RULE`); tags finishing out of order and a prerelease (which must move no
  alias) have been exercised only by tests, not by a real release.
- **0.3.11 and earlier are unsigned** and have no provenance or release record
  ([image-verification.md](release/image-verification.md#assurances-not-provided)).
- **The version shown in the UI** is the package version, so a build from `main` reports
  the last released version (`0.5.1`) until the next release is cut.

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
- **GitHub PATs, GitHub Enterprise Server and GitHub Enterprise Cloud with data residency are
  experimental** (ledger support matrix): no real GHES host or `*.ghe.com` tenant has been run.
- **Provider-side credential revocation** is noticed only when Hangar next calls the provider
  (the next sync, opening the repository picker, an agent verification, a remediation check,
  or a fix preview or write — single, bulk or agent): until then the connection still reports
  its credential as usable.
- **Dependency graph**: on a private or forked repository `dependency_graph` is `unknown`,
  because GitHub's refusal there does not say whether the graph is off; the disabled case has
  not been observed on a real account yet
  ([#255](https://github.com/get2knowio/hangar/issues/255)).

## Sync and quota

- **An unchanged poll is not free**: one quota-consuming request per unchanged GitHub
  repository in the mocked measurement, plus one per read that answers 404 (an unprotected
  branch, no release, no code scanning); ETags are kept in memory (a restart pays a full read);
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
- **The SPA loads fonts from Google Fonts** in the operator's browser
  ([data sent](operator-guide.md#data-stored-and-data-sent)).

## Remediation

- **Bulk writes are off by default** (`HANGAR_BULK_WRITES=false`) until a real-provider bulk run
  is recorded ([#235](https://github.com/get2knowio/hangar/issues/235)).
- **Agent fix PRs are off by default and unverified against a real provider**: with
  `HANGAR_AGENT_FIX_PR=true` an agent can open one approval-bound fix PR per previewed change
  ([agent-mcp.md](agent-mcp.md)); the real-provider run is
  [#238](https://github.com/get2knowio/hangar/issues/238).
- **Hangar never deletes a branch**: closed or merged `hangar/*` review branches stay until you
  delete them.

## Project

- **Private vulnerability reporting is not enabled** on the repository as of 2026-12-16;
  [SECURITY.md](../SECURITY.md) gives the interim route.
- **Nobody has been named to meet the seven-day acknowledgment target** in SECURITY.md (an open
  owner decision; ledger `SECURITY-ACK`).
